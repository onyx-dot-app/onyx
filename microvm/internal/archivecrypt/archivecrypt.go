// Package archivecrypt encrypts a session archive as a stream of AES-256-GCM
// chunks. The Session saves section of microvm/README.md gives the format.
package archivecrypt

import (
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
	headerSize = 12
	tagSize    = 16
	sealedSize = ChunkSize + tagSize
)

// ErrInvalid: the stream is not a valid archive for this key (wrong key,
// changed, truncated or reordered data).
var ErrInvalid = errors.New("the encrypted archive is not valid for this key")

// SealedSize returns the encrypted size of n plaintext bytes.
func SealedSize(n int64) int64 {
	return headerSize + n + max(1, (n+ChunkSize-1)/ChunkSize)*tagSize
}

func newAEAD(key []byte) (cipher.AEAD, error) {
	b, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	return cipher.NewGCM(b)
}

func nonce(header []byte, i uint64, final bool) ([]byte, error) {
	// A wrapped index would use a nonce again.
	if i > math.MaxUint32 {
		return nil, errors.New("the archive has too many chunks")
	}
	n := binary.BigEndian.AppendUint32(append([]byte{}, header[5:]...), uint32(i))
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
	i      uint64
}

// NewWriter writes the header to w and returns a writer that encrypts to
// w. Close writes the last chunk; it does not close w.
func NewWriter(w io.Writer, key []byte) (io.WriteCloser, error) {
	aead, err := newAEAD(key)
	if err != nil {
		return nil, err
	}
	h := append([]byte("OXSA\x01"), make([]byte, headerSize-5)...)
	_, _ = rand.Read(h[5:])
	if _, err := w.Write(h); err != nil {
		return nil, err
	}
	return &writer{w: w, aead: aead, header: h, buf: make([]byte, 0, sealedSize)}, nil
}

func (w *writer) seal(final bool) error {
	n, err := nonce(w.header, w.i, final)
	if err != nil {
		return err
	}
	w.i++
	_, err = w.w.Write(w.aead.Seal(w.buf[:0], n, w.buf, w.header))
	w.buf = w.buf[:0]
	return err
}

func (w *writer) Write(p []byte) (int, error) {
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

func (w *writer) Close() error { return w.seal(true) }

type reader struct {
	r      io.Reader
	aead   cipher.AEAD
	header []byte
	// in holds one byte read ahead from the next chunk, to know if a chunk
	// is the last one.
	in    []byte
	plain []byte
	i     uint64
	err   error
}

// NewReader returns a reader that decrypts r. Read returns ErrInvalid
// (wrapped) when r is not a complete archive sealed with key.
func NewReader(r io.Reader, key []byte) (io.Reader, error) {
	aead, err := newAEAD(key)
	if err != nil {
		return nil, err
	}
	return &reader{r: r, aead: aead, in: make([]byte, 0, sealedSize+1)}, nil
}

func (r *reader) Read(p []byte) (int, error) {
	for len(r.plain) == 0 && r.err == nil {
		r.err = r.next()
	}
	n := copy(p, r.plain)
	r.plain = r.plain[n:]
	if len(r.plain) > 0 {
		return n, nil
	}
	return n, r.err
}

func isEOF(err error) bool { return errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) }

// next decrypts one chunk. It returns io.EOF after the last chunk. The
// header is the additional data of each chunk, so a changed header fails.
func (r *reader) next() error {
	if r.header == nil {
		h := make([]byte, headerSize)
		if _, err := io.ReadFull(r.r, h); isEOF(err) {
			return ErrInvalid
		} else if err != nil {
			return err
		}
		r.header = h
	}
	have := len(r.in)
	k, err := io.ReadFull(r.r, r.in[have:sealedSize+1])
	r.in = r.in[:have+k]
	final := err != nil
	if final && !isEOF(err) {
		return err
	}
	chunk := r.in
	if !final {
		chunk = r.in[:sealedSize]
	}
	n, err := nonce(r.header, r.i, final)
	if err != nil {
		return err
	}
	if r.plain, err = r.aead.Open(nil, n, chunk, r.header); err != nil {
		return fmt.Errorf("%w: chunk %d", ErrInvalid, r.i)
	}
	r.i++
	if final {
		return io.EOF
	}
	r.in = append(r.in[:0], r.in[sealedSize])
	return nil
}
