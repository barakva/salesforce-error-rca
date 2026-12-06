# Agent test cases

Each folder is one case in the layout `claude plugin eval` reads: `prompt.md`, `case.yaml`, `graders/`, and `files/` with the pasted error.

The cases use the errors from `examples/demo-org/`, and the record Ids in them come from the maintainer's demo org, so the graders only hold in that org. To run them against your own demo org, deploy the demo, reproduce the errors, and replace the files and Ids.
