## ai.txt / Find code and check changes

> - To test one expected error tag, write `_=parse("bad") catch { invalid: return }?` and then `assert(false)` in a dedicated test. The expected tag returns from the test. Other tags propagate and a successful parse reaches the assertion.
- In a separate `sample.qq` test, write `_=parse("bad") catch { badline: return }?` then `assert(false)`. Only `badline` passes. Other tags propagate. A successful parse fails the assertion.
