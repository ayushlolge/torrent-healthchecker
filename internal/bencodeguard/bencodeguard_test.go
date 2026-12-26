package bencodeguard

import (
	"bytes"
	"strings"
	"testing"
)

func TestDefaultOptions(t *testing.T) {
	opts := DefaultOptions()
	if opts.MaxBytes != 2<<20 {
		t.Fatalf("MaxBytes = %d, want %d", opts.MaxBytes, 2<<20)
	}
	if opts.MaxDepth != 32 {
		t.Fatalf("MaxDepth = %d, want 32", opts.MaxDepth)
	}
	if opts.MaxStringLen != 2<<20 {
		t.Fatalf("MaxStringLen = %d, want %d", opts.MaxStringLen, 2<<20)
	}
	if opts.MaxItems != 200_000 {
		t.Fatalf("MaxItems = %d, want 200000", opts.MaxItems)
	}
}

func TestValidateValidInputs(t *testing.T) {
	valid := [][]byte{
		[]byte("i0e"),
		[]byte("i42e"),
		[]byte("i-42e"),
		[]byte("i1234567890123456789e"),  // exactly 19 digits
		[]byte("i-1234567890123456789e"), // sign + 19 digits
		[]byte("0:"),
		[]byte("4:spam"),
		[]byte("le"),
		[]byte("de"),
		[]byte("l4:spami42ee"),
		[]byte("d3:bar4:spam3:fooi42ee"),
		[]byte("d4:infod4:name4:test5:filesld6:lengthi100e4:pathl8:file.txteeeee"),
	}

	for _, in := range valid {
		if err := Validate(in, Options{}); err != nil {
			t.Fatalf("Validate(%q) unexpected error: %v", in, err)
		}
	}
}

func TestValidateDepthLimits(t *testing.T) {
	depth32 := append(bytes.Repeat([]byte("l"), 32), bytes.Repeat([]byte("e"), 32)...)
	if err := Validate(depth32, Options{}); err != nil {
		t.Fatalf("depth 32 should succeed, got: %v", err)
	}

	depth33 := append(bytes.Repeat([]byte("l"), 33), bytes.Repeat([]byte("e"), 33)...)
	if err := Validate(depth33, Options{}); err == nil {
		t.Fatalf("depth 33 should fail under DefaultOptions")
	}

	// Dicts also contribute to depth
	dictDepth33 := append(bytes.Repeat([]byte("d1:a"), 32), []byte("le")...)
	dictDepth33 = append(dictDepth33, bytes.Repeat([]byte("e"), 32)...)
	if err := Validate(dictDepth33, Options{}); err == nil {
		t.Fatalf("dict+list depth 33 should fail")
	}
}

func TestValidateRejectsMalformedAndAdversarial(t *testing.T) {
	tests := []struct {
		name string
		data []byte
		opts Options
	}{
		{name: "empty", data: nil},
		{name: "empty_slice", data: []byte{}},
		{name: "max_bytes", data: []byte("4:spam"), opts: Options{MaxBytes: 5}},
		{name: "trailing_garbage_int", data: []byte("i1e2:ab")},
		{name: "trailing_garbage_dict", data: []byte("deextra")},
		{name: "int_empty", data: []byte("ie")},
		{name: "int_negative_zero", data: []byte("i-0e")},
		{name: "int_leading_zero", data: []byte("i01e")},
		{name: "int_negative_leading_zero", data: []byte("i-01e")},
		{name: "int_double_zero", data: []byte("i00e")},
		{name: "int_plus", data: []byte("i+1e")},
		{name: "int_non_digit", data: []byte("i1ae")},
		{name: "int_unterminated", data: []byte("i123")},
		{name: "int_20_digits", data: []byte("i12345678901234567890e")},
		{name: "int_neg_20_digits", data: []byte("i-12345678901234567890e")},
		{name: "int_over_20_digits", data: []byte("i123456789012345678901e")},
		{name: "int_neg_over_20_digits", data: []byte("i-123456789012345678901e")},
		{name: "str_leading_zero", data: []byte("01:a")},
		{name: "str_double_zero", data: []byte("00:")},
		{name: "str_negative_len", data: []byte("-1:a")},
		{name: "str_missing_len", data: []byte(":a")},
		{name: "str_non_digit_len", data: []byte("1a:ab")},
		{name: "str_truncated", data: []byte("5:abcd")},
		{name: "str_unterminated_len", data: []byte("12")},
		{name: "str_exceeds_max_string_len", data: []byte("5:hello"), opts: Options{MaxStringLen: 4}},
		{name: "list_unterminated", data: []byte("li1e")},
		{name: "dict_unterminated", data: []byte("d1:ai1e")},
		{name: "dict_odd_elements", data: []byte("d1:ae")},
		{name: "dict_non_string_key_int", data: []byte("di1ei2ee")},
		{name: "dict_non_string_key_list", data: []byte("dlei2ee")},
		{name: "dict_duplicate_key", data: []byte("d1:ai1e1:ai2ee")},
		{name: "dict_duplicate_empty_key", data: []byte("d0:i1e0:i2ee")},
		{name: "dict_nested_duplicate_key", data: []byte("d1:xd1:ai1e1:ai2eee")},
		{name: "max_items_exceeded", data: []byte("li1ei2ei3ee"), opts: Options{MaxItems: 3}},
		{name: "unknown_token", data: []byte("x")},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			if err := Validate(tc.data, tc.opts); err == nil {
				t.Fatalf("Validate(%q) succeeded, want error", tc.data)
			}
		})
	}
}

func TestValidateMaxItemsExactBoundary(t *testing.T) {
	// "li1ei2ee" has 3 items: list + 2 ints
	if err := Validate([]byte("li1ei2ee"), Options{MaxItems: 3}); err != nil {
		t.Fatalf("expected 3 items to pass MaxItems=3, got: %v", err)
	}
	// "d1:ai1ee" has 3 items: dict + key + val
	if err := Validate([]byte("d1:ai1ee"), Options{MaxItems: 3}); err != nil {
		t.Fatalf("expected 3 items to pass MaxItems=3, got: %v", err)
	}
	if err := Validate([]byte("d1:ai1ee"), Options{MaxItems: 2}); err == nil {
		t.Fatalf("expected 3 items to fail MaxItems=2")
	}
}

func TestValidateStringLenHugeNumber(t *testing.T) {
	// Ensure huge declared string length does not overflow or allocate.
	in := []byte(strings.Repeat("9", 30) + ":a")
	if err := Validate(in, Options{}); err == nil {
		t.Fatalf("expected huge string length to fail")
	}
}

func TestValidatePrefix(t *testing.T) {
	header := []byte("d8:msg_typei1e5:piecei0e10:total_sizei4ee")
	trailing := bytes.Repeat([]byte("Z"), 2048)
	input := append(append([]byte(nil), header...), trailing...)

	consumed, err := ValidatePrefix(input, Options{MaxBytes: 1024, MaxDepth: 4, MaxStringLen: 256, MaxItems: 32})
	if err != nil {
		t.Fatalf("ValidatePrefix unexpected error: %v", err)
	}
	if consumed != len(header) {
		t.Fatalf("ValidatePrefix consumed = %d, want %d", consumed, len(header))
	}
	if !bytes.Equal(input[consumed:], trailing) {
		t.Fatal("trailing bytes mismatch")
	}

	if _, err := ValidatePrefix(input, Options{MaxBytes: len(header) - 1, MaxDepth: 4, MaxStringLen: 256, MaxItems: 32}); err == nil {
		t.Fatal("expected ValidatePrefix to reject leading value exceeding MaxBytes")
	}
	if _, err := ValidatePrefix([]byte("d1:ai1e1:ai2eeEXTRA"), Options{MaxBytes: 64, MaxDepth: 4}); err == nil {
		t.Fatal("expected ValidatePrefix to reject duplicate dict keys")
	}
	deep := append([]byte(strings.Repeat("l", 5)+strings.Repeat("e", 5)), []byte("EXTRA")...)
	if _, err := ValidatePrefix(deep, Options{MaxBytes: 64, MaxDepth: 4}); err == nil {
		t.Fatal("expected ValidatePrefix to reject excessive depth")
	}
	if _, err := ValidatePrefix(nil, Options{}); err == nil {
		t.Fatal("expected ValidatePrefix to reject empty input")
	}
}
