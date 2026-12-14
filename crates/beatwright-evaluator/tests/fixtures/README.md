# Exact-time regression fixture

The plan, batch and expected result come from the independent Python reference.
The native and Wasm tests use the same bytes.

| File            | SHA-256                                                          |
| --------------- | ---------------------------------------------------------------- |
| `plan.json`     | ac9eb739913f47bda878ea32575f378d08401b8e51306e8a7613dd7cd690976d |
| `batch.json`    | 4806b1273de90176699a7dd616486065f245b9c7d91c901c3c9f48ea66c52956 |
| `expected.json` | eb6eefcafc169e359247177d4beaadd80fb18b78feca01d464f9212a847536d7 |

`forward-{plan,batch,expected}.json` covers authored forward references and
canonical depth-first ordering.

| File                    | SHA-256                                                          |
| ----------------------- | ---------------------------------------------------------------- |
| `forward-plan.json`     | 2e33daf0ad9b77ffdb1b8c0c0ac19a02d4f83b62ec60b5167b53c14c2d145cdb |
| `forward-batch.json`    | 2623b6a8b1f2f5f3bb2a61e88ede21e44a1b8302e395fb85e868424f63727c58 |
| `forward-expected.json` | 70ab44be15824748a5dbe091bc2ce94b3ff6193c25536be7ed9770c15203c391 |
