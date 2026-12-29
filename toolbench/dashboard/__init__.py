"""
Live, read-only dashboard for a campaign of toolbench runs.

`toolbench dashboard <dir>` serves a local web page showing every run under
`<dir>`: which trials are queued, running, finished or interrupted, how each
cell is scoring so far, spend against budget, and each finished run's
`summary.txt`. See `state` for how the snapshot is derived from run
directories and `server` for the HTTP surface.

Another program's page can show the same dashboard in one of its own views:
`assets()` names the page's files, `CampaignReader` reads a directory, and
`answer(reader, route, query)` replies to what the page asks. The page's
script draws it with `ToolbenchDashboard.mount` (static/dashboard.js).
"""

from toolbench.dashboard.server import answer, assets, serve
from toolbench.dashboard.state import CampaignReader

__all__ = ["CampaignReader", "answer", "assets", "serve"]
