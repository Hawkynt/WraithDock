#!/usr/bin/env bash
set -euo pipefail
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
# The framework of the installed SDK: the dated archive decides which .NET that is.
dotnet run --nologo -p:SmokeTfm="net$(dotnet --version | cut -d. -f1).0"
