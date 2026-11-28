#!/bin/bash
# Mac: double-click to start Enclave from this key (runs Enclave/start.command). See docs/MAC.md.
exec /bin/bash "$(cd "$(dirname "$0")" && pwd -P)/Enclave/start.command"
