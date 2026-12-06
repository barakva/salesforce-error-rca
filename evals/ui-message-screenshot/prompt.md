---
tags: [sf-error-rca]
max_turns: 60
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Write, Edit, Bash]
---

A rep sent me a screenshot when they tried to mark a deal Closed Won. Here's the text from it:

We can't save this record because the “Opportunity | Closed Won | Update Account” process failed. Give your Salesforce admin these details. CANNOT_EXECUTE_FLOW_TRIGGER: This error occurred when the flow tried to update records: FIELD_CUSTOM_VALIDATION_EXCEPTION: Industry is required for direct customers.. You can look up ExceptionCode values in the SOAP API Developer Guide.

Why is this happening? Alias rca-demo.
