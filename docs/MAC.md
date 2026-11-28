# Enclave on a Mac (task 12)

The Mac launcher works like `start.ps1` on Windows: the engine (Ollama), Python, models,
temp files and your vault all stay on the key, and when you quit, the engine stops and the
key's `tmp` folder is deleted. Nothing is installed on the Mac.

What ends up on the key (next to the Windows files):

```
Start-Enclave-Mac.command          double-click this on a Mac
Enclave/start.command              the Mac launcher itself
Enclave/runtime/python-mac-arm64/  portable Python for Apple silicon Macs (M1, M2, ...)
Enclave/runtime/lib-mac-arm64/     Python libraries (cryptography) for that Python
Enclave/runtime/ollama-mac/        portable Ollama engine for macOS
```

The models (`Enclave/models`), your vault (`Enclave/data`) and `config.json` are shared with
Windows, so the same key, PIN and memories work on both.

## 0. The key must be exFAT

A Mac can read an NTFS key but **cannot write to it**, so Enclave can't save anything there.
To use the key on a Mac, it has to be formatted **exFAT** (works on Windows and Mac). On
Windows, exFAT means: always use Settings → Eject key before pulling it out, or Windows says
the key is damaged. Check in Finder: select the key → File → Get Info → "Format".

## 1. Add the Mac engine to the key (once, on a Mac)

`make_key.ps1` (on Windows) already copies `start.command` and `Start-Enclave-Mac.command` to
the key. The Mac versions of Python and Ollama have to be added once, from a Mac, because they
are downloaded as Mac files. Plug in the key, open **Terminal** and run (replace `ENCLAVE`
with your key's name as shown in Finder):

```bash
K="/Volumes/ENCLAVE/Enclave"
cd "$K/runtime"

# Ollama engine for macOS (one file for Apple silicon and Intel)
curl -L -o ollama-darwin.tgz https://github.com/ollama/ollama/releases/latest/download/ollama-darwin.tgz
mkdir -p ollama-mac && tar -xzf ollama-darwin.tgz -C ollama-mac && rm ollama-darwin.tgz
ls ollama-mac          # must show a file called "ollama"

# Portable Python 3.12 for Apple silicon (python-build-standalone)
# Open https://github.com/astral-sh/python-build-standalone/releases, take the newest release and
# copy the link of the file named  cpython-3.12.<x>+<date>-aarch64-apple-darwin-install_only.tar.gz
curl -L -o py.tar.gz "PASTE-THE-LINK-HERE"
mkdir -p python-mac-arm64 && tar -xzf py.tar.gz -C python-mac-arm64 --strip-components 1 && rm py.tar.gz
python-mac-arm64/bin/python3 --version      # must say Python 3.12.x

# The one library Enclave needs, into the key (no cache on the Mac)
python-mac-arm64/bin/python3 -m pip install --no-cache-dir --target lib-mac-arm64 "cryptography>=42"
```

Files downloaded with `curl` in Terminal are not blocked by macOS. If macOS still says
"ollama can't be opened because Apple cannot check it", run once:
`xattr -dr com.apple.quarantine "$K/runtime"`.

*Intel Mac:* same steps, but take the `x86_64-apple-darwin` Python file and use the folder
names `python-mac-x64` and `lib-mac-x64`. The Ollama folder is the same.

## 2. Start Enclave

Double-click **Start-Enclave-Mac.command** in the key's root folder. A Terminal window opens,
shows "Engine ready after N s", and the Enclave window appears. The first time, macOS may ask
"Terminal would like to access files on a removable volume" → **OK**.

The window opens as an app window in Microsoft Edge or Google Chrome if one of them is
installed (with its own throw-away profile on the key, so the Mac's browser keeps no history).
Without either, it opens in your normal browser: then use a private window.

To quit: Settings → Quit Enclave (or Eject key, which then ejects the key in Finder for you).
Closing the window keeps Enclave running; double-clicking the launcher again brings it back.
The Terminal window then says "No traces left on this Mac. You can eject the key."

## 3. What the owner must test by hand (no Mac in CI)

1. Steps 1 and 2 above on a real Mac (Apple silicon), key formatted exFAT.
2. Unlock with your PIN, ask a question, add a memory, quit. Plug the key into the Windows
   laptop: the same memory is there.
3. After quitting, check the Mac has nothing new: `ls -la ~/.ollama "~/Library/Application Support/Ollama"`
   should say "No such file" (unless Ollama was already installed on that Mac), and the
   Terminal line says "No traces left on this Mac".
4. Settings → Eject key: a notification says "Safe to unplug your Enclave key" and the key
   disappears from Finder.
5. Close the Enclave window (not Quit), double-click the launcher again: the window comes back
   without a second engine starting.

## Known limits

- macOS itself may remember that Terminal opened a file on the key (Terminal's window list,
  "Recent Items"). That is the file name only, never your data.
- macOS writes hidden helper files (`.Spotlight-V100`, `.fseventsd`, `._*`) **on the key**, not
  on the Mac. To stop Spotlight indexing the key: `touch /Volumes/ENCLAVE/.metadata_never_index`.
- The Mac engine runs the model on the Mac's own GPU (Metal), so it is usually faster than the
  Snapdragon laptop's CPU.
