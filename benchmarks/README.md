# Evaluate the investigator

Run the offline benchmark from the repository root.

```bash
PYTHONPATH=src python3 -m h2run.benchmark
```

The benchmark compares the offline rules and optional hosted investigator on seven synthetic cases. The classifier case uses the measured result from the [controlled replay demo](../examples/classifier/README.md). Other fixtures cover a failed job after a source change, metric drift, a log-only change, missing evidence, and unchanged results. Each case has a documented expected first check.

The current offline rules get **6 of 7** first checks and **3 of 4** when several checks are available. The missed case changes only an elapsed-time log while the accuracy stays the same. Inspecting the recorded outputs is the expected first check.

## Score the hosted model

Replace `MODEL_ID` with an OpenAI model that supports Structured Outputs. The preview shows the six requests eligible for a model check. Set `OPENAI_API_KEY` in your environment to run the hosted comparison.

```bash
PYTHONPATH=src python3 -m h2run.benchmark --model MODEL_ID
PYTHONPATH=src python3 -m h2run.benchmark --model MODEL_ID --send
```

The JSON report lists the expected and actual checks, total correct, error count, and score on cases with multiple eligible checks. The unchanged case uses the offline finding. A failed call or invalid recommendation is counted as an error and makes the command exit with status 1 after printing the report.

Use the case results to see which checks the model improves or misses. The fixtures measure behavior on these public scenarios. A lab pilot can measure effectiveness on real research workflows.
