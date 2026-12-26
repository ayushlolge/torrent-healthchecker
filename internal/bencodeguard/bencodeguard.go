package bencodeguard

import (
	"errors"
	"fmt"
)

const maxIntDigits = 19

// Options configures structural limits for bencode validation.
type Options struct {
	MaxBytes     int
	MaxDepth     int
	MaxStringLen int
	MaxItems     int
}

// DefaultOptions returns conservative resource limits for untrusted bencode payloads.
func DefaultOptions() Options {
	return Options{
		MaxBytes:     2 << 20,
		MaxDepth:     32,
		MaxStringLen: 2 << 20,
		MaxItems:     200_000,
	}
}

func withDefaults(opts Options) Options {
	def := DefaultOptions()
	if opts.MaxBytes == 0 {
		opts.MaxBytes = def.MaxBytes
	}
	if opts.MaxDepth == 0 {
		opts.MaxDepth = def.MaxDepth
	}
	if opts.MaxStringLen == 0 {
		opts.MaxStringLen = def.MaxStringLen
	}
	if opts.MaxItems == 0 {
		opts.MaxItems = def.MaxItems
	}
	return opts
}

// Validate verifies that data contains a single well-formed bencode value
// within the bounds specified by opts. Zero fields in opts use DefaultOptions().
func Validate(data []byte, opts Options) error {
	opts = withDefaults(opts)
	if len(data) == 0 {
		return errors.New("empty bencode payload")
	}
	if len(data) > opts.MaxBytes {
		return fmt.Errorf("bencode payload size %d exceeds max %d", len(data), opts.MaxBytes)
	}

	p := &parser{
		data: data,
		opts: opts,
	}
	if err := p.parseValue(0); err != nil {
		return err
	}
	if p.pos != len(p.data) {
		return fmt.Errorf("trailing bytes after bencode root at offset %d", p.pos)
	}
	return nil
}

// ValidatePrefix validates the single leading bencode value in data within the
// bounds specified by opts and returns the exact byte offset consumed.
// Trailing bytes after the leading value are allowed.
func ValidatePrefix(data []byte, opts Options) (int, error) {
	opts = withDefaults(opts)
	if len(data) == 0 {
		return 0, errors.New("empty bencode payload")
	}
	if len(data) > opts.MaxBytes {
		data = data[:opts.MaxBytes]
	}

	p := &parser{
		data: data,
		opts: opts,
	}
	if err := p.parseValue(0); err != nil {
		return 0, err
	}
	return p.pos, nil
}

type parser struct {
	data  []byte
	pos   int
	opts  Options
	items int
}

func (p *parser) addItem() error {
	p.items++
	if p.items > p.opts.MaxItems {
		return fmt.Errorf("bencode item count exceeds max %d", p.opts.MaxItems)
	}
	return nil
}

func (p *parser) parseValue(depth int) error {
	if depth > p.opts.MaxDepth {
		return fmt.Errorf("bencode depth %d exceeds max %d", depth, p.opts.MaxDepth)
	}
	if p.pos >= len(p.data) {
		return errors.New("unexpected end of bencode input")
	}

	switch b := p.data[p.pos]; {
	case b == 'i':
		return p.parseInt()
	case b == 'l':
		return p.parseList(depth + 1)
	case b == 'd':
		return p.parseDict(depth + 1)
	case b >= '0' && b <= '9':
		return p.parseString()
	default:
		return fmt.Errorf("unexpected bencode token %q at offset %d", b, p.pos)
	}
}

func (p *parser) parseInt() error {
	if err := p.addItem(); err != nil {
		return err
	}
	p.pos++ // consume 'i'
	if p.pos >= len(p.data) {
		return errors.New("unterminated bencode integer")
	}

	negative := false
	if p.data[p.pos] == '-' {
		negative = true
		p.pos++
		if p.pos >= len(p.data) {
			return errors.New("unterminated bencode integer")
		}
	}

	start := p.pos
	for p.pos < len(p.data) && p.data[p.pos] != 'e' {
		c := p.data[p.pos]
		if c < '0' || c > '9' {
			return fmt.Errorf("invalid byte %q in bencode integer at offset %d", c, p.pos)
		}
		if p.pos-start+1 > maxIntDigits {
			return fmt.Errorf("bencode integer exceeds %d digits", maxIntDigits)
		}
		p.pos++
	}
	if p.pos >= len(p.data) {
		return errors.New("unterminated bencode integer")
	}

	digits := p.pos - start
	if digits == 0 {
		return errors.New("empty bencode integer")
	}
	if negative && digits == 1 && p.data[start] == '0' {
		return errors.New("invalid -0 bencode integer")
	}
	if digits > 1 && p.data[start] == '0' {
		return errors.New("leading zero in bencode integer")
	}

	p.pos++ // consume 'e'
	return nil
}

func (p *parser) parseString() error {
	_, err := p.parseStringBytes()
	return err
}

func (p *parser) parseStringBytes() ([]byte, error) {
	if err := p.addItem(); err != nil {
		return nil, err
	}

	start := p.pos
	length := 0
	for p.pos < len(p.data) && p.data[p.pos] != ':' {
		c := p.data[p.pos]
		if c < '0' || c > '9' {
			return nil, fmt.Errorf("invalid byte %q in bencode string length at offset %d", c, p.pos)
		}
		if p.pos > start && p.data[start] == '0' {
			return nil, errors.New("leading zero in bencode string length")
		}
		digit := int(c - '0')
		if digit > p.opts.MaxStringLen || length > (p.opts.MaxStringLen-digit)/10 {
			return nil, fmt.Errorf("bencode string length exceeds max %d", p.opts.MaxStringLen)
		}
		length = length*10 + digit
		p.pos++
	}
	if p.pos == start || p.pos >= len(p.data) {
		return nil, errors.New("unterminated bencode string length")
	}

	p.pos++ // consume ':'
	if length > len(p.data)-p.pos {
		return nil, errors.New("truncated bencode string")
	}
	valueStart := p.pos
	p.pos += length
	return p.data[valueStart:p.pos], nil
}

func (p *parser) parseList(depth int) error {
	if depth > p.opts.MaxDepth {
		return fmt.Errorf("bencode depth %d exceeds max %d", depth, p.opts.MaxDepth)
	}
	if err := p.addItem(); err != nil {
		return err
	}
	p.pos++ // consume 'l'

	for p.pos < len(p.data) && p.data[p.pos] != 'e' {
		if err := p.parseValue(depth); err != nil {
			return err
		}
	}
	if p.pos >= len(p.data) {
		return errors.New("unterminated bencode list")
	}
	p.pos++ // consume 'e'
	return nil
}

func (p *parser) parseDict(depth int) error {
	if depth > p.opts.MaxDepth {
		return fmt.Errorf("bencode depth %d exceeds max %d", depth, p.opts.MaxDepth)
	}
	if err := p.addItem(); err != nil {
		return err
	}
	p.pos++ // consume 'd'

	var seen map[string]struct{}
	for p.pos < len(p.data) && p.data[p.pos] != 'e' {
		keyOffset := p.pos
		if c := p.data[p.pos]; c < '0' || c > '9' {
			return fmt.Errorf("bencode dict key must be string at offset %d", p.pos)
		}
		keyBytes, err := p.parseStringBytes()
		if err != nil {
			return err
		}
		if seen == nil {
			seen = make(map[string]struct{})
		}
		if _, dup := seen[string(keyBytes)]; dup {
			return fmt.Errorf("duplicate bencode dict key at offset %d", keyOffset)
		}
		seen[string(keyBytes)] = struct{}{}
		if p.pos >= len(p.data) || p.data[p.pos] == 'e' {
			return errors.New("bencode dict missing value for key")
		}
		if err := p.parseValue(depth); err != nil {
			return err
		}
	}
	if p.pos >= len(p.data) {
		return errors.New("unterminated bencode dict")
	}
	p.pos++ // consume 'e'
	return nil
}
