---
name: scheduled-review
description: Create or maintain scheduled checks with permission snapshots.
metadata: {"requires.tools": ["schedule_task", "list_scheduled_tasks", "update_scheduled_task", "cancel_scheduled_task"]}
---
Use when the user explicitly asks for a scheduled device review. List current tasks to avoid duplicates. Confirm the intended timezone from conversation; use an explicit timezone. Create only the requested schedule, then report next execution and permissions. Updating a task must preserve its permission snapshot. A failed execution is not a successful review.
