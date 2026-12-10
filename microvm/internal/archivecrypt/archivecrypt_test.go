package archivecrypt

import (
	"bytes"
	"crypto/rand"
	"errors"
	"io"
	"testing"
)

func key(t *testing.T) []byte {
	t.Helper()
	k := make([]byte, KeySize)
	if _, err := rand.Read(k); err != nil {
		t.Fatal(err)
	}
	return k
}

func seal(t *testing.T, k, plain []byte) []byte {
	t.Helper()
	var out bytes.Buffer
	w, err := NewWriter(&out, k)
	if err != nil {
		t.Fatal(err)
	}
	// Odd write sizes cross the chunk edges.
	for p := plain; len(p) > 0; {
		n := min(len(p), 10007)
		if _, err := w.Write(p[:n]); err != nil {
			t.Fatal(err)
		}
		p = p[n:]
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if got, want := int64(out.Len()), SealedSize(int64(len(plain))); got != want {
		t.Fatalf("sealed %d bytes, SealedSize says %d", got, want)
	}
	return out.Bytes()
}

func open(k, sealed []byte) ([]byte, error) {
	r, err := NewReader(bytes.NewReader(sealed), k)
	if err != nil {
		return nil, err
	}
	return io.ReadAll(r)
}

func TestRoundTrip(t *testing.T) {
	k := key(t)
	for _, n := range []int{0, 1, ChunkSize - 1, ChunkSize, ChunkSize + 1, 3 * ChunkSize, 3*ChunkSize + 77} {
		plain := make([]byte, n)
		_, _ = rand.Read(plain)
		got, err := open(k, seal(t, k, plain))
		if err != nil {
			t.Fatalf("%d bytes: %v", n, err)
		}
		if !bytes.Equal(got, plain) {
			t.Fatalf("%d bytes: the plaintext changed", n)
		}
	}
}

func TestSealedIsNotPlain(t *testing.T) {
	k := key(t)
	plain := bytes.Repeat([]byte("cookie"), 1000)
	if bytes.Contains(seal(t, k, plain), []byte("cookie")) {
		t.Fatal("the sealed stream contains the plaintext")
	}
}

func TestRejects(t *testing.T) {
	k := key(t)
	plain := make([]byte, 3*ChunkSize+100)
	_, _ = rand.Read(plain)
	sealed := seal(t, k, plain)
	chunk := func(i int) []byte {
		start := headerSize + i*sealedSize
		return sealed[start:min(start+sealedSize, len(sealed))]
	}
	join := func(parts ...[]byte) []byte { return bytes.Join(parts, nil) }
	header := sealed[:headerSize]

	flipped := bytes.Clone(sealed)
	flipped[headerSize+ChunkSize+5] ^= 1
	badHeader := bytes.Clone(sealed)
	badHeader[6] ^= 1

	cases := map[string][]byte{
		"tampered byte":         flipped,
		"tampered nonce prefix": badHeader,
		"truncated mid chunk":   sealed[:len(sealed)-10],
		"truncated at a chunk":  sealed[:headerSize+2*sealedSize],
		"last chunk dropped":    join(header, chunk(0), chunk(1), chunk(2)),
		"chunks reordered":      join(header, chunk(1), chunk(0), chunk(2), chunk(3)),
		"chunk repeated":        join(header, chunk(0), chunk(0), chunk(1), chunk(2), chunk(3)),
		"data after the end":    join(sealed, []byte{0}),
		"header only":           header,
		"short header":          sealed[:5],
		"empty":                 nil,
	}
	for name, data := range cases {
		if _, err := open(k, data); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s: err %v, want ErrInvalid", name, err)
		}
	}
	if _, err := open(key(t), sealed); !errors.Is(err, ErrInvalid) {
		t.Errorf("wrong key: err %v, want ErrInvalid", err)
	}
}

func TestEmptyInputNeedsItsFinalChunk(t *testing.T) {
	k := key(t)
	sealed := seal(t, k, nil)
	if got, err := open(k, sealed); err != nil || len(got) != 0 {
		t.Fatalf("got %d bytes, err %v", len(got), err)
	}
	if _, err := open(k, sealed[:headerSize]); !errors.Is(err, ErrInvalid) {
		t.Fatalf("header only: err %v, want ErrInvalid", err)
	}
}

func TestKeySize(t *testing.T) {
	if _, err := NewWriter(io.Discard, make([]byte, 16)); err == nil {
		t.Fatal("NewWriter accepted a 16-byte key")
	}
	if _, err := NewReader(bytes.NewReader(nil), nil); err == nil {
		t.Fatal("NewReader accepted an empty key")
	}
}
