# Document reader

Turns a document into Markdown so that Copilot can read it. It is a reduced
copy of Microsoft [MarkItDown](https://github.com/microsoft/markitdown)
0.1.10 (MIT) and the packages that needs, packed into the app. Nothing has to
be installed, and nothing leaves the Mac: the engine starts
`read.py FILE` as a process of its own, in a macOS sandbox without network
and without the right to write files, with a limit of 90 seconds.

| Kind | Extensions |
|---|---|
| Word and other texts | .docx .docm .dotx, and .doc .rtf .odt through the `textutil` of macOS |
| Excel | .xlsx .xlsm .xltx .xls |
| PowerPoint | .pptx .pptm .ppsx |
| PDF | .pdf, also one that forbids copying; not one that asks for a password |
| Others | .msg (Outlook), .epub, .zip |

Scanned pages, pictures and sound are not read.

## What differs from MarkItDown

- Left out: everything that uses the network (web addresses, YouTube,
  Wikipedia, Bing, RSS, Azure), pictures, sound, plugins and the command line.
- The kind of a file is told by its first bytes and its parts instead of the
  `magika` model, so onnxruntime and numpy are not needed.
- Workbooks are read with openpyxl and xlrd directly instead of pandas: hidden
  sheets are marked, and a formula that was never calculated is shown.
- `<!-- Page n -->` stands before each page of a PDF.
- `stand_ins/` takes the place of Pillow, pypdfium2 and cryptography, of which
  reading text needs next to nothing. Decryption uses CommonCrypto of macOS.

What is left has one package with machine code, lxml, in one copy per Python
version from 3.11 to 3.15, each for Apple silicon and Intel.

## Packing

```sh
python3.13 build.py OUT
```

downloads the files named in `packages.txt` once, checks their SHA-256 and
writes the reader into the folder OUT. `./build.sh` does that for the app. To
use it with an engine that is not packed, set `ULAK_DOCUMENTS` to that folder;
the tests in `../tests/test_document_reader.py` need it too, or a built app.
