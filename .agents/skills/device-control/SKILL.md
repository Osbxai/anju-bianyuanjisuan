---
name: device-control
description: Inspect device evidence and execute only declared authorized commands.
metadata: {"requires.tools": ["inspect_device", "use_command"]}
---
Use for state checks and explicit device control. Do not use for diagnosis or unrequested changes. Inspect first, choose only a declared command, execute once, then read the receipt. Report virtual execution and unavailable evidence clearly. Do not repeat a timed-out effect without checking its command record.

For multi-command tasks, check whether the model declares a job. If use_device_job is available, read jobs.txt through the skill resource reader before proposing the job. Never manufacture a job or bypass its explicit approval.
