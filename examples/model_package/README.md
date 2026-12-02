# Runnable Python adapter example

Input payload:

```json
{"features":{"x":[1,2,3]},"index":["a","b","c"],"metadata":{}}
```

Expected predictions: `[3.0, 5.0, 7.0]`.

The adapter is executed in a child process. Production deployments must use the OCI runtime; `local-dev` is an explicit opt-in for trusted code only.
