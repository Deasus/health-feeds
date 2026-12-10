# fsis-inbox

Bulletin addresses for the `fsis` feed (see the main branch README). Not written by the conductor.

`inbox.json` → `{"bulletins": [{"url", "subject", "sent", "added", "how"}]}`. Only addresses of the form
`https://content.govdelivery.com/accounts/USFSIS/bulletins/<hex id>` are read; anything else is ignored.
Append new rows; never remove one (the feed remembers which it has read).
