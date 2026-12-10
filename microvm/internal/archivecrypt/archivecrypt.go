// Package archivecrypt encrypts a session archive as a stream of AES-256-GCM
// chunks.
//
// Format: a 12-byte header (magic "OXSA", version 1, a random 7-byte nonce
// prefix), then chunks of ChunkSize plaintext bytes, each sealed with a
// 16-byte tag. The last chunk can be shorter or empty and is always present.
// The nonce of chunk i is prefix || uint32 big-endian i || final, where final
// is 1 for the last chunk and 0 for the others. The header is the additional
// data of each chunk. A moved, removed, added or changed chunk fails to open.
package archivecrypt

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
)

const (
	// KeySize is the data key size (AES-256).
	KeySize = 32
	// ChunkSize is the plaintext size of each chunk but the last.
	ChunkSize  = 64 << 10
	version    = 1
	prefixSize = 7
	headerSize = 4 + 1 + prefixSize
	tagSize    = 16
	sealedSize = ChunkSize + tagSize
)

var magic = []byte("OXSA")

// ErrInvalid: the stream is not a valid archive for this key (wrong key,
// changed, truncated or reordered data).
var ErrInvalid = errors.New("the encrypted archive is not valid for this key")

// SealedSize returns the encrypted size of n plaintext bytes.
func SealedSize(n int64) int64 {
	chunks := max(1, (n+ChunkSize-1)/ChunkSize)
	return headerSize + n + chunks*tagSize
}

func newAEAD(key []byte) (cipher.AEAD, error) {
	if len(key) != KeySize {
		return nil, fmt.Errorf("the data key must have %d bytes", KeySize)
	}
	b, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	return cipher.NewGCM(b)
}

func nonce(prefix []byte, i uint64, final bool) ([]byte, error) {
	if i > math.MaxUint32 {
		return nil, errors.New("the archive has too many chunks")
	}
	n := make([]byte, 0, 12)
	n = append(n, prefix...)
	n = binary.BigEndian.AppendUint32(n, uint32(i))
	if final {
		return append(n, 1), nil
	}
	return append(n, 0), nil
}

type writer struct {
	w      io.Writer
	aead   cipher.AEAD
	header []byte
	buf    []byte
	out    []byte
	i      uint64
	closed bool
}

// NewWriter writes the header to w and returns a writer that encrypts to
// w. Close writes the last chunk; it does not close w.
func NewWriter(w io.Writer, key []byte) (io.WriteCloser, error) {
	aead, err := newAEAD(key)
	if err != nil {
		return nil, err
	}
	h := make([]byte, headerSize)
	copy(h, magic)
	h[4] = version
	if _, err := rand.Read(h[5:]); err != nil {
		return nil, err
	}
	if _, err := w.Write(h); err != nil {
		return nil, err
	}
	return &writer{w: w, aead: aead, header: h, buf: make([]byte, 0, ChunkSize), out: make([]byte, 0, sealedSize)}, nil
}

func (w *writer) seal(final bool) error {
	n, err := nonce(w.header[5:], w.i, final)
	if err != nil {
		return err
	}
	w.out = w.aead.Seal(w.out[:0], n, w.buf, w.header)
	w.buf = w.buf[:0]
	w.i++
	_, err = w.w.Write(w.out)
	return err
}

func (w *writer) Write(p []byte) (int, error) {
	if w.closed {
		return 0, errors.New("write after close")
	}
	total := len(p)
	for len(p) > 0 {
		if len(w.buf) == ChunkSize {
			if err := w.seal(false); err != nil {
				return total - len(p), err
			}
		}
		k := min(ChunkSize-len(w.buf), len(p))
		w.buf = append(w.buf, p[:k]...)
		p = p[k:]
	}
	return total, nil
}

func (w *writer) Close() error {
	if w.closed {
		return nil
	}
	w.closed = true
	return w.seal(true)
}

type reader struct {
	r      io.Reader
	aead   cipher.AEAD
	header []byte
	in     []byte
	plain  []byte
	i      uint64
	done   bool
	err    error
}

// NewReader returns a reader that decrypts r. Read returns ErrInvalid
// (wrapped) when r is not a complete archive sealed with key.
func NewReader(r io.Reader, key []byte) (io.Reader, error) {
	aead, err := newAEAD(key)
	if err != nil {
		return nil, err
	}
	return &reader{r: r, aead: aead, in: make([]byte, sealedSize+1)}, nil
}

func (r *reader) Read(p []byte) (int, error) {
	for len(r.plain) == 0 {
		if r.err != nil {
			return 0, r.err
		}
		if r.done {
			return 0, io.EOF
		}
		r.err = r.next()
	}
	n := copy(p, r.plain)
	r.plain = r.plain[n:]
	return n, nil
}

func invalid(format string, a ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{ErrInvalid}, a...)...)
}

func (r *reader) next() error {
	if r.header == nil {
		h := make([]byte, headerSize)
		if _, err := io.ReadFull(r.r, h); err != nil {
			return readErr(err, "short header")
		}
		if !bytes.Equal(h[:4], magic) || h[4] != version {
			return invalid("unknown header")
		}
		r.header = h
		r.in = r.in[:0]
	}
	// r.in holds one byte read ahead from the next chunk, if any.
	have := len(r.in)
	r.in = r.in[:sealedSize+1]
	k, err := io.ReadFull(r.r, r.in[have:])
	r.in = r.in[:have+k]
	final := false
	switch {
	case err == nil:
	case errors.Is(err, io.EOF), errors.Is(err, io.ErrUnexpectedEOF):
		final = true
	default:
		return err
	}
	chunk := r.in
	if !final {
		chunk = r.in[:sealedSize]
	}
	if len(chunk) < tagSize {
		return invalid("truncated")
	}
	n, err := nonce(r.header[5:], r.i, final)
	if err != nil {
		return err
	}
	plain, err := r.aead.Open(nil, n, chunk, r.header)
	if err != nil {
		return invalid("chunk %d", r.i)
	}
	r.i++
	r.plain = plain
	if final {
		r.done = true
	} else {
		r.in = append(r.in[:0], r.in[sealedSize])
	}
	return nil
}

func readErr(err error, msg string) error {
	if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
		return invalid("%s", msg)
	}
	return err
}
