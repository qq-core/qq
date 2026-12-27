## ai.txt / Standard library

- Start at `i=0`. In `while unicode.next(s,&i)? as cp: ...`, each scalar is a `uint`. Use `unicode.is_id_start(cp as u32)` for the first scalar of a Unicode 17 identifier and `unicode.is_id_continue(cp as u32)` for the rest.
- `unicode.floor_char_boundary(s,n)` rounds a byte offset down to a scalar boundary. To borrow whole grapheme clusters, start at `i=0` and use `while unicode.next_grapheme(s,&i)? as part: ...`.
- `unicode.case_fold_eq("Straße","STRASSE")` is true. Case folding skips normalization. `unicode.nfc(s)?` returns an owned `Buf` in NFC.
