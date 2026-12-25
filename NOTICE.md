# Notices

Ulak Bar's engine needs nothing besides Python's standard library. The
document reader next to it contains other open source projects, and some of
the engine's data is derived from others.

## Document reader

`engine/documents/markitdown/` is a reduced and changed copy of Microsoft
MarkItDown 0.1.10 (https://github.com/microsoft/markitdown), licence MIT,
Copyright (c) Microsoft Corporation; its licence is in that folder, and what
was changed is in `engine/documents/README.md`.

The app also contains these packages, reduced to what
reading needs, each with its licence in
`Contents/Resources/documents/licenses`. `engine/documents/packages.txt`
names the exact files they come from.

| Package | Version | Licence |
|---|---|---|
| [beautifulsoup4](https://pypi.org/project/beautifulsoup4/) | 4.15.0 | MIT |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/) | 3.5.3 | MIT |
| [cobble](https://pypi.org/project/cobble/) | 0.1.4 | BSD, by Michael Williamson; its package carries no licence text |
| [defusedxml](https://pypi.org/project/defusedxml/) | 0.7.1 | PSF |
| [et_xmlfile](https://pypi.org/project/et_xmlfile/) | 2.0.0 | MIT |
| [lxml](https://pypi.org/project/lxml/) | 6.2.1 | BSD-3-Clause; contains libxml2 and libxslt, MIT |
| [mammoth](https://pypi.org/project/mammoth/) | 1.13.1 | BSD-2-Clause |
| [markdownify](https://pypi.org/project/markdownify/) | 1.2.4 | MIT |
| [olefile](https://pypi.org/project/olefile/) | 0.47 | BSD |
| [openpyxl](https://pypi.org/project/openpyxl/) | 3.1.5 | MIT |
| [pdfminer.six](https://pypi.org/project/pdfminer.six/) | 20260107 | MIT |
| [pdfplumber](https://pypi.org/project/pdfplumber/) | 0.11.11 | MIT |
| [python-pptx](https://pypi.org/project/python-pptx/) | 1.0.2 | MIT |
| [soupsieve](https://pypi.org/project/soupsieve/) | 4.1.6 | MIT |
| [typing_extensions](https://pypi.org/project/typing_extensions/) | 4.16.0 | PSF-2.0 |
| [xlrd](https://pypi.org/project/xlrd/) | 2.0.2 | BSD |
| [XlsxWriter](https://pypi.org/project/XlsxWriter/) | 3.3.7 | BSD-2-Clause |

## Secret detection rules

The content rule table in `engine/ulak/core/redact/rules.py` is seeded from the public rule sets of the following projects. The
patterns were rewritten for Python `re`, bounded, and in several cases
changed (different minimum lengths, open-ended lengths where a vendor
documents its tokens as opaque, a placeholder filter on the generic
rules). Any error in the result is ours, not theirs.

The upstream LICENSE files were read on 2026-10-18 from their public
repositories and again on 2026-10-26, when the two copyright lines below
were compared with them and found to match. This verifies the cited license text, not the complete
provenance of every local pattern or a full legal compliance audit.

### gitleaks

- Project: https://github.com/gitleaks/gitleaks
- Licence: MIT
- Copyright (c) 2019 Zachary Rice
- Used: the token prefixes and lengths of the vendor rules (AWS, GitHub,
  GitLab, Slack, Google, OpenAI, Anthropic, Stripe, SendGrid, Twilio, npm,
  PyPI, Hugging Face, Databricks, Azure, JWT, Telegram, Discord), the
  private key block rule, the generic assignment rule, and the
  `gitleaks:allow` inline comment that ulak also honours.

The MIT licence of gitleaks requires that its copyright notice and
permission notice be included with copies or substantial portions of the
software:

```
MIT License

Copyright (c) 2019 Zachary Rice

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### detect-secrets

- Project: https://github.com/Yelp/detect-secrets
- Licence: Apache License 2.0
- Copyright 2017-2018 Yelp Inc.
- Used: the keyword-based assignment detection that the
  `generic_assignment_unquoted` and `generic_assignment_json` rules
  follow, the basic auth URL rule, the entropy thresholds of the optional
  entropy rule (4.5 bits per character for base64, 3.0 for hex, with the
  digits-only penalty), and the `pragma: allowlist secret` inline comment
  that ulak also honours.

No source code of detect-secrets is included. Under the Apache License
2.0, a work that is derived from it states that changes were made: the
patterns above were rewritten for this project and differ from the
originals. The complete upstream license is included in
`licenses/detect-secrets-APACHE-2.0.txt`. Upstream source:
https://raw.githubusercontent.com/Yelp/detect-secrets/master/LICENSE.
