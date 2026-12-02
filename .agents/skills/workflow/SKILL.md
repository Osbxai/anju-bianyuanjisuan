---
name: workflow
description: Create or update device-scoped event workflows.
metadata: {"requires.tools": ["list_workflows", "save_workflow", "set_workflow_enabled", "delete_workflow"]}
---
Use for user-requested event automation. Do not create unsolicited recurring effects. List existing rules first, preserve unrelated rules, then save a validated definition limited to the current device. Use only currently authorized action tools. Read back the saved rule and clearly report whether it is enabled. On validation failure correct the named field before saving again.
