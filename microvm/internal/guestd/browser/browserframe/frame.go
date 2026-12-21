// Package browserframe reads and writes the JSON frames of the browser
// service: a 4-byte big-endian length of the rest, a kind byte, then the
// payload.
package browserframe

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
)

const kindJSON = 1

const maxFrame = 16 << 20

// WriteJSON writes v as one JSON frame.
func WriteJSON(w io.Writer, v any) error {
	payload, err := json.Marshal(v)
	if err != nil {
		return err
	}
	buf := make([]byte, 5+len(payload))
	binary.BigEndian.PutUint32(buf, uint32(1+len(payload)))
	buf[4] = kindJSON
	copy(buf[5:], payload)
	_, err = w.Write(buf)
	return err
}

// ReadJSON reads one frame, which must be JSON, into v.
func ReadJSON(r io.Reader, v any) error {
	var head [5]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		return err
	}
	n := binary.BigEndian.Uint32(head[:4])
	if n == 0 || n > maxFrame {
		return fmt.Errorf("bad frame length %d", n)
	}
	payload := make([]byte, n-1)
	if _, err := io.ReadFull(r, payload); err != nil {
		return err
	}
	if head[4] != kindJSON {
		return errors.New("not a JSON frame")
	}
	return json.Unmarshal(payload, v)
}
