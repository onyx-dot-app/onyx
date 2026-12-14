package docs

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf16"
)

// object is a JSON object that keeps its key order, because docs.json order is
// the order of the site navigation.
type object []member

type member struct {
	Key   string
	Value any
}

func (o object) get(key string) (any, bool) {
	for _, m := range o {
		if m.Key == key {
			return m.Value, true
		}
	}
	return nil, false
}

// with sets key like a Python dict does: an existing key keeps its position.
func (o object) with(key string, value any) object {
	out := slices.Clone(o)
	for i, m := range out {
		if m.Key == key {
			out[i].Value = value
			return out
		}
	}
	return append(out, member{key, value})
}

func decodeJSON(data []byte) (any, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	value, err := decodeValue(dec)
	if err != nil {
		return nil, err
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("unexpected data after the top-level value")
	}
	return value, nil
}

func decodeValue(dec *json.Decoder) (any, error) {
	tok, err := dec.Token()
	if err != nil {
		return nil, err
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return tok, nil
	}
	if delim == '[' {
		list := []any{}
		for dec.More() {
			item, err := decodeValue(dec)
			if err != nil {
				return nil, err
			}
			list = append(list, item)
		}
		_, err := dec.Token()
		return list, err
	}
	obj := object{}
	for dec.More() {
		key, err := dec.Token()
		if err != nil {
			return nil, err
		}
		value, err := decodeValue(dec)
		if err != nil {
			return nil, err
		}
		obj = obj.with(key.(string), value)
	}
	_, err = dec.Token()
	return obj, err
}

var jsonInt = regexp.MustCompile(`^-?(0|[1-9][0-9]*)$`)

// encodeJSON writes value the way Python's json.dumps(value, indent=2) does:
// non-ASCII characters escaped, ints as written, floats in repr form.
func encodeJSON(b *strings.Builder, value any, indent string) {
	inner := indent + "  "
	switch v := value.(type) {
	case object:
		if len(v) == 0 {
			b.WriteString("{}")
			return
		}
		b.WriteString("{")
		for i, m := range v {
			if i > 0 {
				b.WriteString(",")
			}
			b.WriteString("\n" + inner)
			encodeJSON(b, m.Key, inner)
			b.WriteString(": ")
			encodeJSON(b, m.Value, inner)
		}
		b.WriteString("\n" + indent + "}")
	case []any:
		if len(v) == 0 {
			b.WriteString("[]")
			return
		}
		b.WriteString("[")
		for i, item := range v {
			if i > 0 {
				b.WriteString(",")
			}
			b.WriteString("\n" + inner)
			encodeJSON(b, item, inner)
		}
		b.WriteString("\n" + indent + "]")
	case string:
		b.WriteString(`"`)
		for _, r := range v {
			switch {
			case r == '"':
				b.WriteString(`\"`)
			case r == '\\':
				b.WriteString(`\\`)
			case r == '\n':
				b.WriteString(`\n`)
			case r == '\r':
				b.WriteString(`\r`)
			case r == '\t':
				b.WriteString(`\t`)
			case r == '\b':
				b.WriteString(`\b`)
			case r == '\f':
				b.WriteString(`\f`)
			case r >= ' ' && r <= '~':
				b.WriteRune(r)
			case r > 0xffff:
				high, low := utf16.EncodeRune(r)
				fmt.Fprintf(b, `\u%04x\u%04x`, high, low)
			default:
				fmt.Fprintf(b, `\u%04x`, r)
			}
		}
		b.WriteString(`"`)
	case json.Number:
		s := v.String()
		switch {
		case s == "-0":
			b.WriteString("0")
		case jsonInt.MatchString(s):
			b.WriteString(s)
		default:
			f, _ := strconv.ParseFloat(s, 64)
			b.WriteString(pythonFloatRepr(f))
		}
	case bool:
		b.WriteString(strconv.FormatBool(v))
	case nil:
		b.WriteString("null")
	}
}

// pythonFloatRepr formats f like Python's repr(float): the shortest digits
// that round-trip, in positional form when the decimal point falls within 16
// digits, else in exponent form with at least two exponent digits.
func pythonFloatRepr(f float64) string {
	sign := ""
	if math.Signbit(f) {
		sign, f = "-", -f
	}
	mantissa, exp, _ := strings.Cut(strconv.FormatFloat(f, 'e', -1, 64), "e")
	digits := strings.Replace(mantissa, ".", "", 1)
	exponent, _ := strconv.Atoi(exp)
	point := exponent + 1
	switch {
	case point <= -4 || point > 16:
		fraction := ""
		if len(digits) > 1 {
			fraction = "." + digits[1:]
		}
		expSign := "+"
		if exponent < 0 {
			expSign, exponent = "-", -exponent
		}
		return fmt.Sprintf("%s%s%se%s%02d", sign, digits[:1], fraction, expSign, exponent)
	case point <= 0:
		return sign + "0." + strings.Repeat("0", -point) + digits
	case point >= len(digits):
		return sign + digits + strings.Repeat("0", point-len(digits)) + ".0"
	default:
		return sign + digits[:point] + "." + digits[point:]
	}
}
