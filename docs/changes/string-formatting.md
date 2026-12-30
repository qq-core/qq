## ai.txt / Expressions and control flow

- For `x uint=42`, bind `use text=f"{x:08x}"` before taking `s=text.as_str()`. Use `s` while `text` is alive and unchanged. To append `0000002a` to a `str.Buf`, call `out.push_uint_fmt(x,(1<<8)|8)`. The low byte sets the minimum width. For decimal `00000042`, use `out.push_uint_fmt(x,8)`.
