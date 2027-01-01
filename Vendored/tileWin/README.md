# tileWin widget header

`tilewin-widget.h` from [tileWin](https://github.com/KsmBl/tileWin) at commit `56a1227e9ee0` on `main` (`widgets/tilewin-widget.h`, widget API 2, the first with the widget's own right-click entries; no release tag holds it yet), verbatim, under the MIT licence in `LICENSE.txt`.

The node's status widget (`src/wraithdock/node/tilewin/wraithdock-status.c`) is compiled against it in `tests/test_status_widget.py`, so the widget is checked against the API it is written for without tileWin installed. On a node, the taskbar compiles the widget against its own installed copy.
