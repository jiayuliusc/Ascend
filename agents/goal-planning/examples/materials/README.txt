All materials here are synthetic practice data created for GoalPlanner.
They are not LinkedIn records, validated benchmarks, real research or career evidence.

regression.csv: 100 rows; numeric input_a/input_b; input_b missing on rows divisible by17.
For target outcome use only input_a/input_b as predictors. For secondary_outcome,
exclude both outcome columns and row_id. Document any imputation and split seed.

experiment*.csv: separate synthetic samples, 60 rows each, 30 per cohort A/B.
These are uncertainty/sensitivity exercises; no real causal claim is supported.

commerce.sql: can be loaded with Python's built-in sqlite3.executescript.
Paid revenue: North=400, South=0, East=0. Grand total=400.
Repeat paid customers (at least two paid orders): customer_id=1, revenue=200.

Start with the official references linked in each assignment. Notebook/library
installation belongs in a separate learner exercise environment, not GoalPlanner's runtime.
No external packages are required to inspect the CSVs or load the SQL fixture.
