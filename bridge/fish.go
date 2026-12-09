package bridge

import (
	"bytes"
	"encoding/binary"
	json "encoding/json/v2"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"strings"
	"time"

	"github.com/coder/websocket"
	header "github.com/skrashevich/quasar-go-genproto/proto/alice/protos/api/alicekit/events/common/event_header"
	stream "github.com/skrashevich/quasar-go-genproto/proto/alice/protos/api/alicekit/events/stream_control"
	tts_speak "github.com/skrashevich/quasar-go-genproto/proto/alice/protos/api/alicekit/events/tts_speak"
	server "github.com/skrashevich/quasar-go-genproto/proto/alice/protos/api/alicekit/protocol/server"

	"quasarbridge/internal/reply"
	"quasarbridge/internal/wire"
)

// Общий HTTP-клиент для синтеза: keep-alive к нашему серверу. Таймаут покрывает
// всё время запроса, включая стрим тела, — держим с запасом под длинные ответы
// (бесплатный тариф Fish тянет длинный текст дольше). Отмену всё равно делает
// контекст запроса (у него свой дедлайн 90с), так что barge-in «стоп» работает.
var fishHTTP = &http.Client{Timeout: 90 * time.Second}

// Размер бинарного аудио-кадра вниз колонке (Ogg самоделимитирующийся).
const fishAudioChunk = 16384

var (
	errFishEmpty  = errors.New("empty text after markup strip")
	errFishNotOgg = errors.New("response is not Ogg/Opus")
)

type fishRequest struct {
	Text  string `json:"text"`
	Model string `json:"model,omitempty"`
}

// Фразы-заставки перед запуском музыки (берём случайную).
// Замените на свои — в любом стиле и количестве.
var musicIntros = []string{
	"Включаю музыку",
	"Сейчас будет музыка",
	"Ставлю музыку",
}

func randomMusicIntro() string {
	return musicIntros[rand.IntN(len(musicIntros))]
}

// synthesizeFish озвучивает текст голосом Fish: тянет готовый Ogg/Opus с нашего
// /tts и СТРИМИТ его вниз колонке по мере поступления (не буферизуя клип целиком
// в память — иначе на длинном ответе мост рискует словить OOM при GOMEMLIMIT).
// Пока аудиопоток вниз ещё не открыт, любая ошибка откатывает на n.synthesize
// (голос Яндекса), чтобы колонка не молчала. Если поток уже начат — откат
// невозможен, только лог.
func (n *Native) synthesizeFish(p *nativeRequest, speech string) error {
	started, err := n.fishStream(p, speech)
	if err != nil {
		if started {
			slog.Warn("fish_tts_deliver_failed", "request", requestTag(p.id), "error", err)
			return err
		}
		slog.Warn("fish_tts_fallback", "request", requestTag(p.id), "error", err)
		return n.synthesize(p, speech)
	}
	return nil
}

// fishStream делает POST на /tts и стримит ответ вниз колонке кадрами
// [streamID uint32][ogg], окаймлёнными TtsSpeak(open) и StreamControl(Close).
// started=true означает, что открывающий кадр уже ушёл вниз — после этого
// фолбэк на голос Яндекса уже невозможен.
func (n *Native) fishStream(p *nativeRequest, speech string) (started bool, err error) {
	clean := strings.Join(strings.Fields(ttsMarkup.ReplaceAllString(speech, "$1")), " ")
	if clean == "" {
		return false, errFishEmpty
	}
	raw, err := json.Marshal(fishRequest{Text: clean, Model: n.FishModel})
	if err != nil {
		return false, err
	}
	req, err := http.NewRequestWithContext(p.ctx, http.MethodPost, n.FishURL, bytes.NewReader(raw))
	if err != nil {
		return false, err
	}
	req.Header.Set("Content-Type", "application/json")
	if n.FishKey != "" {
		req.Header.Set("Authorization", "Bearer "+n.FishKey)
	}
	resp, err := fishHTTP.Do(req)
	if err != nil {
		return false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 2048))
		return false, fmt.Errorf("tts http %d", resp.StatusCode)
	}
	// Проверяем Ogg-сигнатуру ДО открытия потока вниз — при мусоре успеваем
	// откатиться на голос Яндекса.
	sig := make([]byte, 4)
	if _, err := io.ReadFull(resp.Body, sig); err != nil {
		return false, err
	}
	if string(sig) != "OggS" {
		return false, errFishNotOgg
	}
	body := io.MultiReader(bytes.NewReader(sig), resp.Body)

	streamID := rand.Uint32()
	// 1) TtsSpeak — открыть аудиопоток, привязать к ответу p.id, формат opus.
	open := &server.TServerMessage{Message: &server.TServerMessage_Event{Event: &server.TServerMessage_TEvent{
		Header: &header.TEventHeader{MessageId: newID(), RefMessageId: p.id, StreamId: new(int64(streamID))},
		Event:  &server.TServerMessage_TEvent_TtsSpeak{TtsSpeak: &tts_speak.TTtsSpeak{Format: "audio/opus"}},
	}}}
	b, err := (wire.Frame{Server: open, Prefix: []byte("AAPI")}).Marshal()
	if err != nil {
		return false, err
	}
	if err := n.down(p.ctx, websocket.MessageBinary, b); err != nil {
		return false, err
	}
	started = true

	// 2) Стримим тело кадрами [streamID][ogg] по мере чтения — пик памяти ~один
	// буфер, а не весь клип.
	buf := make([]byte, fishAudioChunk)
	total := 0
	for {
		nr, rerr := body.Read(buf)
		if nr > 0 {
			frame := append(binary.BigEndian.AppendUint32(nil, streamID), buf[:nr]...)
			if err := n.down(p.ctx, websocket.MessageBinary, frame); err != nil {
				return true, err
			}
			total += nr
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			return true, rerr
		}
	}

	// 3) StreamControl Close — завершить поток.
	closeMsg := &server.TServerMessage{Message: &server.TServerMessage_StreamControl{StreamControl: &stream.TStreamControl{
		MessageId: p.id, StreamId: int64(streamID),
		Action: &stream.TStreamControl_Close{Close: &stream.TStreamControl_TActionClose{}},
	}}}
	cb, err := (wire.Frame{Server: closeMsg, Prefix: []byte("AAPI")}).Marshal()
	if err != nil {
		return true, err
	}
	if err := n.down(p.ctx, websocket.MessageBinary, cb); err != nil {
		return true, err
	}
	reply.Delivered(p.ctx)
	slog.Info("fish_tts_delivered", "request", requestTag(p.id), "bytes", total)
	return true, nil
}
