# Agent test cases

Each folder is one case in the layout `claude plugin eval` reads: `prompt.md`, `case.yaml`, `graders/`, and `files/` with the pasted error. A case whose input fits in the prompt (for example `user-report-closed-won`, a user's own words) has no `files/`.

The cases use the errors from `examples/demo-org/`, and the record Ids in them come from the maintainer's demo org, so the graders only hold in that org. To run them against your own demo org, deploy the demo, reproduce the errors, and replace the files and Ids.

`FlowInterview` keeps error rows for about 2 weeks. Before you run a case that finds the failure from the user and the time (`user-report-closed-won`), reproduce the demo errors again, and update the time in its prompt.
