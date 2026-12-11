package archivecrypt

import (
	"bytes"
	"encoding/base64"
	"errors"
	"io"
	"testing"
)

var testKey = bytes.Repeat([]byte{7}, KeySize)

func seal(t *testing.T, plain []byte) []byte {
	t.Helper()
	var out bytes.Buffer
	w, err := NewWriter(&out, testKey)
	if err != nil {
		t.Fatal(err)
	}
	// Odd write sizes cross the chunk edges.
	for p := plain; len(p) > 0; p = p[min(len(p), 10007):] {
		if _, err := w.Write(p[:min(len(p), 10007)]); err != nil {
			t.Fatal(err)
		}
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
	for _, n := range []int{0, 1, ChunkSize - 1, ChunkSize, ChunkSize + 1, 3*ChunkSize + 77} {
		plain := bytes.Repeat([]byte("cookie"), n/6+1)[:n]
		sealed := seal(t, plain)
		if n >= 6 && bytes.Contains(sealed, []byte("cookie")) {
			t.Fatalf("%d bytes: the sealed stream contains the plaintext", n)
		}
		if got, err := open(testKey, sealed); err != nil || !bytes.Equal(got, plain) {
			t.Fatalf("%d bytes: err %v or the plaintext changed", n, err)
		}
	}
	// The same vectors are in backend/tests/unit/onyx/microvm/test_archive_crypt.py.
	for plain, b64 := range map[string]string{
		"":               "T1hTQQE4HKmCxAS0zRvl5myIB/sSckCUWRVx5Q==",
		"hello, archive": "T1hTQQH2jgeUI/0+mNcaaayJquKLireuhJyDVI2Ng0Zt0pMkyhha1g4O",
	} {
		sealed, _ := base64.StdEncoding.DecodeString(b64)
		if got, err := open(testKey, sealed); err != nil || string(got) != plain {
			t.Errorf("vector %q: got %q, err %v", plain, got, err)
		}
	}
}

func TestRejects(t *testing.T) {
	sealed := seal(t, bytes.Repeat([]byte{1}, 3*ChunkSize+100))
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
		"other version":         join([]byte("OXSA\x02"), sealed[5:]),
		"truncated mid chunk":   sealed[:len(sealed)-10],
		"last chunk dropped":    join(header, chunk(0), chunk(1), chunk(2)),
		"chunks reordered":      join(header, chunk(1), chunk(0), chunk(2), chunk(3)),
		"data after the end":    join(sealed, []byte{0}),
		"header only":           header,
		"short header":          sealed[:5],
		"empty":                 nil,
	}
	for name, data := range cases {
		if _, err := open(testKey, data); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s: err %v, want ErrInvalid", name, err)
		}
	}
	if _, err := open(bytes.Repeat([]byte{8}, KeySize), sealed); !errors.Is(err, ErrInvalid) {
		t.Errorf("wrong key: err %v, want ErrInvalid", err)
	}
}
