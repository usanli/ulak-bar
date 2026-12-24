# ulak ${turn_id} (session ${session_id}, mode ${mode})

## Instructions
${system}

## Reply protocol
${protocol}

## Project instructions
${instructions}

## Repository
${repo_map}

## Files
${files}

## Warnings
${warnings}

${progress}

## Changed before this session
${baseline}

## Task
${task}

## How to reply
Start with `@@ REPLY ${turn_id}`, then write the blocks for what you want to do next.
Wrap each block in a fence longer than any run of backticks or tildes inside the block, at least four backticks.
Ask for files with READ before editing files you have not seen.
Write every body out in full, without placeholders such as "rest of the code unchanged" or "..." in place of real lines; such words end up in the file as written.
${how_to_reply}
