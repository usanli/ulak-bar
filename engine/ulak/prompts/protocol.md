ulak reads lines that start with `@@`, a space and an upper-case word. Everything else in your reply is prose: I read it, and ulak does not act on it.

Start each reply with `@@ REPLY` and the turn id from the first line of my message, for example `@@ REPLY t1`. Then write one or more blocks:

${verbs}

A block that carries text after its first line ends with a line `@@ END`. Inside an EDIT block, each change is a `@@ SEARCH` line, the exact lines to find, a `@@ REPLACE` line and the lines to put in their place; one EDIT block can hold several such pairs, in file order. The SEARCH text is compared with the file exactly and has to occur there once, so copy it character for character, with its indentation, and add neighbouring lines when a short text would occur more than once. An empty REPLACE section deletes the searched lines.

Paths are relative to the repository root and use forward slashes. Put a path that contains spaces in quotes.

The files I send have no line numbers, and SEARCH text has none either. A file line that starts with `@@` is shown with one extra `@`, so `@@@ END` in a file stands for the line `@@ END`. Copy such lines as you see them, and inside a body write any line that starts with `@@` with one extra `@` in the same way.

Put each block in a fenced code block whose fence is longer than any run of backticks or tildes inside the block, at least four backticks, and keep the `@@ END` line inside the fence.

The results of your blocks come back in my next message, one line per block.

${examples}
