# Native evaluator binding

The PyO3 binding packages the shared Rust evaluator for standard-GIL CPython
3.15. Beatwright uses it to load verified plans, sample exact frames and own
raster resources. Author code uses `beatwright.author`.

Each evaluator owns its plan, selection and result handles and retires them on
close. Calls release the GIL around native work. The Python caller owns the
returned `bytes`. Rust resource counters exclude those bytes. Cancellation is
cooperative. A canceled request returns no partial result.

The [evaluator contract](../beatwright-evaluator/contract.md) describes the
internal plan and batch formats and the shared ownership rules.
