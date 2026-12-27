# Evaluate the investigator

Run the offline benchmark from the repository root.

```bash
PYTHONPATH=src python3 -m h2run.benchmark
```

The benchmark compares the offline rules and optional hosted investigator on seven synthetic cases. The classifier case uses the measured result from the [controlled replay demo](../examples/classifier/README.md). Other fixtures cover a failed job after a source change, metric drift, a log-only change, missing evidence, and unchanged results. Each case has a documented expected first check.

## Seven-case development results

| Investigator | Expected first check | Cases with multiple choices | API calls |
| --- | ---: | ---: | ---: |
| Offline rules at `335a0a3` | 6/7 | 3/4 | 0 |
| GPT-6.3 Astra at `335a0a3`, one run | 6/7 | 3/4 | 6 |
| Offline rules after the file inspection change | 7/7 | 4/4 | 0 |

The two original investigators tied but missed different cases. The rules recommended rerunning a job when only an elapsed-time log changed. Astra recommended file inspection when a numeric score dropped with the same recorded configuration. Both hosted and offline scores include one unchanged case handled locally. Two more cases offer only a single choice.

The updated rules inspect files first when only recorded sizes or checksums change. We used these seven examples to develop the rule, so the improved score measures regression coverage. The [saved run](results/original-335a0a3.json) predates the change and contains no latency or token measurements. Astra matched the expected check on five of the six calls. One run on four decisions with alternatives gives little evidence about performance on new experiments.

## Extended suite

Run 55 additional synthetic comparisons offline. The default command still runs the seven original cases.

```bash
PYTHONPATH=src python3 -m h2run.benchmark --suite extended
```

The suite crosses source, input, library and parameter changes with five outcomes. It also covers simultaneous changes, metric drift, failed jobs, file changes, incomplete evidence and unchanged outcomes. Each case has a reviewable [expected first check](../src/h2run/scenarios.py). For ambiguous cases, the label expresses a preference about what to investigate first. It does not establish causality.

| Offline evaluation | All cases | Multiple choices |
| --- | ---: | ---: |
| Initial run at `8e9aa1f` | 47/55 | 35/43 |
| After the investigation fixes at `ad6197d` | 55/55 | 40/40 |

The original rules recommended rerunning five failed jobs before inspecting their logs. Three more comparisons changed which metrics were present. The changed result file obscured the missing measurements, and the expected action was absent from the candidate list. The fix handles these gaps first, leaving three fewer cases with competing checks. Compare overall counts across these revisions. The multiple-choice subsets differ.

These are development fixtures, including related variations of the same change. They test the intended policy and cannot establish an accuracy rate for independent research projects.

### Hosted comparison on 40 decisions

One [recorded run](results/extended-choices.csv) of `synthetic-investigator-extended-v1` used `--choices-only` with the rules from `ad6197d` and the measurement code from `fe9730a`. We excluded 15 cases with fewer than two eligible checks.

| Investigator | Expected first check | API errors | Median request | Estimated API cost |
| --- | ---: | ---: | ---: | ---: |
| Offline rules | 40/40 | — | — | $0 |
| GPT-6.3 Astra | 35/40 | 0 | 2.716 s | $0.277 |

Astra chose to inspect collected files in all five cases where a numeric metric changed under the same recorded configuration. The reference policy prefers repeating the job to check whether the change recurs. Looking at the files first can also be reasonable. These scores measure agreement with the reference policy. The rules were tuned on this suite and the model saw redacted evidence.

The 40 calls reported 14,314 input tokens, no cached reads or writes, and 4,062 output tokens. At the supplied rates of $8 per million input and $40 per million output tokens, the estimated total was $0.276992. This is a token estimate for that run.

## Score the hosted model

Replace `MODEL_ID` with an OpenAI model that supports Structured Outputs. The preview shows the six requests eligible for a model check. Set `OPENAI_API_KEY` in your environment to run the hosted comparison. Adding `--suite extended` selects 48 requests. Only `--send` makes billable calls.

```bash
PYTHONPATH=src python3 -m h2run.benchmark --model MODEL_ID
PYTHONPATH=src python3 -m h2run.benchmark --model MODEL_ID --send
```

The JSON report lists the expected and actual checks, total correct, error count, and score on cases with multiple eligible checks. The unchanged case uses the offline finding. A failed call or invalid recommendation is counted as an error and makes the command exit with status 1 after printing the report.

Use the case results to see which checks the model improves or misses. The fixtures measure behavior on these public scenarios. A lab pilot can measure effectiveness on real research workflows.

### Measure decisions, latency and cost

Use `--choices-only` to exclude cases where only one check or no check is available. This filters both investigators to the same cases. Preview the 40 requests in the extended suite locally before deciding whether to run them.

```bash
PYTHONPATH=src python3 -m h2run.benchmark --suite extended --choices-only --model MODEL_ID
```

For a paid run, append `--send`. Optionally pass `--prices INPUT CACHED OUTPUT` with the model's current USD rates per million input, cached input and output tokens. For example, `--prices 8 0.40 40` assigns a lower rate to cached reads. Check the [model pricing](https://developers.openai.com/api/docs/pricing) for your service tier first.

The hosted report includes the median elapsed time across attempts, individual request durations in milliseconds, provider token counts and the rates supplied. Duration includes network time and recommendation validation. Local fallbacks do not count as requests. The estimate excludes taxes, credits and service adjustments. It stays `null` if rates are omitted, any attempt lacks usable counts or [cache writes](https://developers.openai.com/api/docs/guides/prompt-caching) require separate pricing. Use the provider dashboard for actual charges.
