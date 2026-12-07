package execs

type ring struct {
	buf   []byte
	start int64
	max   int
}

func (r *ring) append(p []byte) {
	r.buf = append(r.buf, p...)
	if over := len(r.buf) - r.max; over > 0 {
		r.buf = r.buf[over:]
		r.start += int64(over)
	}
}

func (r *ring) total() int64 { return r.start + int64(len(r.buf)) }

func (r *ring) size() int { return cap(r.buf) }

func (r *ring) keep(n int) {
	n = min(n, len(r.buf))
	if cap(r.buf) <= n {
		return
	}
	var nb []byte
	if n > 0 {
		nb = make([]byte, n)
		copy(nb, r.buf[len(r.buf)-n:])
	}
	r.start += int64(len(r.buf) - n)
	r.buf = nb
}

func (r *ring) read(off int64, n int) (data []byte, gapTo int64, next int64) {
	if off < r.start {
		gapTo = r.start
		off = r.start
	}
	if off >= r.total() {
		return nil, gapTo, off
	}
	i := int(off - r.start)
	j := min(i+n, len(r.buf))
	data = make([]byte, j-i)
	copy(data, r.buf[i:j])
	return data, gapTo, off + int64(len(data))
}
