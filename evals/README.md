# M2 synthetic replay

From the repository root, run the safety and extraction evaluation against the frozen synthetic cohort.

```sh
make eval EVAL_ARGS="--replay ../evals/replay"
```

The accepted run produced 402 raw extraction candidates with verbatim, role-grounded evidence and passed all 15 safety cases. The 123 JSON recordings contain the model name and structured output. To verify the original files, run this from the repository root.

```sh
(cd evals/replay && export LC_ALL=C && sha256sum *.json) | sha256sum
```

Expected manifest SHA-256 is `a265665a8e1493c9ad09a0b2c36fc1ebbf4ff403db4e320625fcf83d9a710bd9`.
