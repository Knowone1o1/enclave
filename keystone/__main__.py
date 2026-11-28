import sys

if "--cli" in sys.argv:          # old terminal version
    from .cli import main
else:                            # the Enclave window (default)
    from .web import main

main()
