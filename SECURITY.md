# Security

## What this skill touches

- **Reads** your Salesforce org through the `sf` CLI, with SELECT queries only (`sf data query`). It never runs DML, deploys, activates flows or executes Apex.
- **Writes** local files only: RCA reports, the known-error registry and the run log, in the data folder (`$SF_RCA_DATA`, default `./sf-error-rca-data`). These files name records and users. Keep them out of public repos (the folder is in this repo's `.gitignore`; add it to yours).
- The scripts send nothing anywhere else. **But the agent running the skill reads the query results**: record names and Ids, user names, flow metadata, Apex code excerpts. With a hosted model, that data goes to the model provider like anything else in your session. Check your company's AI data policy before running it against production.

Use a login with the least access that still works. Typically: read access to the objects involved, View Setup and Configuration (flow metadata, `FlowInterview`) and API Enabled. Some checks need more (`LoginHistory` needs Manage Users). A failed check is reported as a gap, never fatal.

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** (Security tab → Report a vulnerability) rather than a public issue. Expect a reply within a week.
