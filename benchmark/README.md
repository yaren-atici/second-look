# Repeat the tests

These scripts run the code of this repo on the same queries again. The answers of the model are saved in `answers`, so you don't need Ollama or a graphics card, and it takes a few minutes. The result for every single query is in `results`.

You need the [BIRD](https://bird-bench.github.io/) dev databases, unzipped, and these files:

- `NL2SQL-Bugs-with-evidence.json` from [NL2SQL-BUGs](https://github.com/HKUSTDial/NL2SQL-Bugs-Benchmark)
- `arcwise_plat_sql_only_with_diff.json` from [text_to_sql_benchmarks](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks), the corrected answers
- `benchmarks/results/bird_dev/predict_dev.json` from [schemagate](https://github.com/ashishsinha1602/schemagate), the queries of the strong model

```
python benchmark/score.py NL2SQL-Bugs-with-evidence.json dev_databases
python benchmark/strong_model.py predict_dev.json arcwise_plat_sql_only_with_diff.json dev_databases
```

What you should see:

```
300 queries, 24 data checks
right decisions: 86.0%
wrong queries it stopped at: 137 of 146
right queries it stopped at: 33 of 154
right when it says fine: 93.1%
```

```
checks: stopped at 37 of 89 wrong queries and 7 of 407 right ones
first look: stopped at 58 of 89 wrong queries and 41 of 407 right ones
```

The first time I ran the 300 queries the result was 84.7%. After that I changed one rule, so 84.7% is the clean number and 86.0% is a bit optimistic. Two of the data checks were written after I read some mistakes of the strong model.

To ask a model again and not use the saved answers, add `--live` with the name of the model. That takes about an hour on a laptop.

BIRD is shared under CC BY-SA 4.0. Its questions and databases are not copied here, only the ids and the answers of my tool.
