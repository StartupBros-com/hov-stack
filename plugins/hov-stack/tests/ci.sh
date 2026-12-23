#!/usr/bin/env bash
# The hov-stack plugin's offline suite, run by release/scripts/plugin-ci.sh from the plugin root.
# It covers the agent-swarm skill's two scripts (record.py and round.py). Their tests build
# throwaway git repositories under the system temp folder, stand in for gh and for GitHub with
# local fakes, and reach no network.
set -euo pipefail
cd "$(dirname "$0")/../skills/agent-swarm/scripts"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest test_record test_tries test_round
