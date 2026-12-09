#!/usr/bin/env bash
set -euo pipefail
javac -d out Hello.java && java -cp out Hello
