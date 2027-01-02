# Third-Party Notices

This file records the licenses identified for the direct Python dependencies declared
in `requirements.txt`, plus selected native/system components installed by the
production Docker image. It is an index of notices, not a replacement for the
upstream license texts or the complete machine-readable software inventory.

RelaxBo's own source code is licensed under the MIT License in [LICENSE](./LICENSE).
That license does not replace or relicense third-party components listed below.

**PR image-evidence snapshot — CI #1245** (run `52994412546`, PR head `54c09c380befc26e381214ab02f10dd53f1e4d21`, image-build source commit `b5dc74e038265606156962ec68c209a7bdf3c431`): production Docker image ID `sha256:88ea2d7e9853ff81d9c7cb1ec0090a7887a9c17c65bcf141c70a91073e7ae08c`; CPython base image digest `python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2`; matching license-evidence artifact `18341393405` (ZIP SHA-256 `165469a67724b0ea39e4642c224d5acae95551eeb798ebe8cc11e2542341b0f7`) and SBOM artifact `18342172890` (ZIP SHA-256 `31bbb350d9ecfd1ebe5c87bb52e863292523d0545b94043449b527120fde3050`). All 53 workflow steps passed; the regression suite ran 617 tests with 59 skipped, and PostgreSQL/MySQL integration checks passed. The evidence `SUMMARY.json` reports 62 Python distributions, 140 Python license files, 342/342 Debian copyright files, 2,312 binary candidates, and zero collection/scan errors. The matching SBOM contains 417 SPDX packages and 7,319 CycloneDX components; 98 declared licenses are `NOASSERTION`, 329 conclusions are absent or `NOASSERTION`, and 10 records have both fields unresolved. CPython 3.12.16 license evidence was collected from the official source archive after verifying its SHA-256 against metadata inherited from the pinned base image. Both artifacts expire `2027-03-31T15:53:22Z`. This is a dated image-evidence snapshot for the exact tested PR head, not a legal clearance; later documentation-only commits are validated by their own CI runs.

**Reviewed matching CI image evidence snapshot — CI #1210** (run `52828061453`, PR head `557fa031306e780a6d4193a2edf80d78372a2b24`, workflow merge/source commit `bf900419b4933e610f08514f89deece70f5f060c`): image `sha256:a56f80ff954f56794b5178fb91b40f56c85165d58d50244ea5cc89d660f9abe8`; CPython base image digest `python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2`; license-evidence artifact ID `18273008420` (SHA-256 `fce0a93c080a777f8f803012b71026059de83511f952bbbd00f55e467c94ac3e`); SBOM artifact ID `18273686083` (SHA-256 `ef4250002d691476ec18c2e78f867332b6d3215936967b143d949bd9f01982dc`). The evidence bundle reports 62 Python distributions, 140 Python license files, 342/342 Debian copyright files, 2,312 binary candidates, and zero collection errors. The matching SBOM reports 417 SPDX packages and 7,319 CycloneDX components; unresolved `NOASSERTION` metadata remains subject to manual upstream review. CPython 3.12.16 license text is recorded with verified source archive SHA-256 `b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c`. Both artifacts expire at `2027-03-30T19:54:45Z`. This pair is the fixed baseline evidence snapshot for the initial review; see the separate CI #1245 PR verification snapshot above. Later runs create separate artifact pairs; compare only artifacts from the same run. These are build-specific technical observations, not a legal compliance verdict.

**Previous successful PR verification — CI #1219** (run `52965993734`, PR head `9b8f51496966f2bc93624d73e403890e95712159`, workflow merge/source commit `02ec8383792cdbc460aa0c5b4c618bff86200d18`): production Docker image ID `sha256:f510908d2a49931efa0b52a02f1066d5e3274d0bfded70ddfa9d6a3d08b0e8af`; matching license-evidence artifact `18329613852` (ZIP SHA-256 `17668e16ebc414bd6e19640764d1a371c23f5c4c2b3b2b7cbf8d39e5de1163bb`) and SBOM artifact `18329299523` (ZIP SHA-256 `a5ca2b4a92c76df919a982fa854cd11d71a33d94962ff690da9c704a83f0b4a2`). All 53 workflow steps passed, including regression tests, production Docker build, SPDX/CycloneDX generation and evidence collection. `SUMMARY.json` reports 62 Python distributions, 140 Python license files, 342/342 Debian copyright files, 2,312 binary candidates, and zero collection errors. The matching SBOM contains 417 SPDX packages and 7,319 CycloneDX components; 98 declared licenses are `NOASSERTION`, 329 conclusions are absent or `NOASSERTION`, and 10 records have both fields unresolved. Both artifacts expire `2027-03-31T12:37:55Z`. The unresolved records were rechecked against this run's component paths and matching evidence files; see the triage section below. This is build-specific technical evidence, not legal clearance.

**Previous successful PR verification — CI #1218** (run `52865562497`, PR head `2d6ff02faac2e7a29d403d905476bca1e3c5c80a`, workflow merge/source commit `a695c4f3d9009565ff76e31c23e728b11a33d977`): production image `sha256:3d0285185c836855004df24273987f0a22ac88f5ede5fb5441b132ed29ab3d08`; matching license-evidence artifact `18288327493` (SHA-256 `27eb08ef9ab9f17cd6c7c815cb3fe190f66070e789b1d2b27dbffb02dae46452`) and SBOM artifact `18289066555` (SHA-256 `ec2c76624383e32505ca7c0dc92a91961033a52797e081a2a799fa2ec611755f`). The run passed all 53 workflow steps, including the complete regression suite and production Docker/SBOM/license-evidence build. Its evidence bundle reports 62 Python distributions, 140 Python license files, 342/342 Debian copyright files, 2,312 binary candidates, and zero scan/copy errors. The matching SBOM contains 417 SPDX packages and 7,319 CycloneDX components; 98 declared licenses are `NOASSERTION`, 329 conclusions are absent or `NOASSERTION`, and 10 records have both fields unresolved. Both artifacts expire `2027-03-30T23:52:18Z`. This is build-specific evidence, not a legal compliance verdict.


## Direct Python dependencies

Versions below match the pins in `requirements.txt`. The `regex` requirement is
not exactly pinned; its constraint is `regex>=2024.5.15`, so the selected version
can vary between builds.

| Component | Required version | Identified license | Notes |
|---|---:|---|---|
| [python-telegram-bot](https://pypi.org/project/python-telegram-bot/22.8/) | 22.8 | LGPL-3.0-only (selected library license) | Upstream v22.8 documentation identifies LGPL-3 for the library and states that applications using it need not themselves be LGPL. The distribution also includes a dual-license notice offering GPLv3 or LGPLv3; this project records LGPL-3.0-only for use of the unmodified library. Preserve the upstream license texts; reassess if modifying or redistributing the library itself. |
| [python-dotenv](https://pypi.org/project/python-dotenv/1.0.1/) | 1.0.1 | BSD-3-Clause | |
| [nest-asyncio](https://pypi.org/project/nest-asyncio/1.6.0/) | 1.6.0 | BSD | |
| [cachetools](https://pypi.org/project/cachetools/5.5.0/) | 5.5.0 | MIT | |
| [psutil](https://pypi.org/project/psutil/6.1.0/) | 6.1.0 | BSD-3-Clause | |
| [cryptography](https://pypi.org/project/cryptography/43.0.3/) | 43.0.3 | Apache-2.0 OR BSD-3-Clause | Upstream offers the alternative licenses. |
| [asyncpg](https://pypi.org/project/asyncpg/0.32.0/) | 0.32.0 | Apache-2.0 | |
| [asyncmy](https://pypi.org/project/asyncmy/0.3.0/) | 0.3.0 | Apache-2.0 | |
| [aiosqlite](https://pypi.org/project/aiosqlite/0.20.0/) | 0.20.0 | MIT | |
| [aiohttp](https://pypi.org/project/aiohttp/3.10.10/) | 3.10.10 | Apache-2.0 | |
| [aiofiles](https://pypi.org/project/aiofiles/24.1.0/) | 24.1.0 | Apache-2.0 | |
| [requests](https://pypi.org/project/requests/2.32.3/) | 2.32.3 | Apache-2.0 | |
| [urllib3](https://pypi.org/project/urllib3/2.2.3/) | 2.2.3 | MIT | |
| [chardet](https://pypi.org/project/chardet/5.2.0/) | 5.2.0 | LGPL-2.1-or-later | |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/3.4.0/) | 3.4.0 | MIT | |
| [python-multipart](https://pypi.org/project/python-multipart/0.0.17/) | 0.0.17 | Apache-2.0 | |
| [Pillow](https://pypi.org/project/Pillow/13.0.0/) | 13.0.0 | MIT-CMU | |
| [qrcode](https://pypi.org/project/qrcode/8.0/) | 8.0 | BSD | See the license file included with the exact upstream release. |
| [opencv-python-headless](https://pypi.org/project/opencv-python-headless/4.10.0.84/) | 4.10.0.84 | MIT (wrapper); Apache-2.0 (OpenCV) | The wheel bundles FFmpeg under LGPL-2.1 and may contain other third-party binaries; retain and consult the wheel's `LICENSE-3RD-PARTY.txt` for the complete component notices. |
| [pytesseract](https://pypi.org/project/pytesseract/0.3.13/) | 0.3.13 | Apache-2.0 | Python wrapper; native Tesseract is listed separately below. |
| [pyzbar](https://pypi.org/project/pyzbar/0.1.9/) | 0.1.9 | MIT | The native ZBar shared library is LGPL-2.1; see below. |
| [SpeechRecognition](https://pypi.org/project/SpeechRecognition/3.10.4/) | 3.10.4 | BSD-3-Clause | The tested distribution includes CMU Sphinx language/data files with a BSD-style notice and separate FLAC executables accompanied by a GPL-2.0 license text. PyAudio is a separate optional package, not part of the SpeechRecognition distribution; it does not appear in this image's 62-distribution inventory or SBOM. These component licenses do not change the SpeechRecognition library's BSD-3-Clause license; retain the bundled notices. |
| [pydub](https://pypi.org/project/pydub/0.25.1/) | 0.25.1 | MIT | |
| [pandas](https://pypi.org/project/pandas/2.2.3/) | 2.2.3 | BSD-3-Clause | |
| [openpyxl](https://pypi.org/project/openpyxl/3.1.5/) | 3.1.5 | MIT | |
| [plotly](https://pypi.org/project/plotly/5.24.1/) | 5.24.1 | MIT | |
| [ReportLab](https://pypi.org/project/reportlab/4.2.5/) | 4.2.5 | BSD | See the upstream `license.txt` for the full terms and copyright notices. |
| [Markdown](https://pypi.org/project/Markdown/3.7/) | 3.7 | BSD-3-Clause | |
| [bleach](https://pypi.org/project/bleach/6.1.0/) | 6.1.0 | Apache-2.0 | |
| [Jinja2](https://pypi.org/project/Jinja2/3.1.4/) | 3.1.4 | BSD | |
| [deep-translator](https://pypi.org/project/deep-translator/1.11.4/) | 1.11.4 | MIT | |
| [python-whois](https://pypi.org/project/python-whois/0.9.5/) | 0.9.5 | MIT | |
| [regex](https://pypi.org/project/regex/) | >=2024.5.15 | Apache-2.0 AND CNRI-Python | The requirement is a lower bound, not an exact pin. The exact version resolved by each production build must be read from that build's evidence artifact. Review the installed distribution's bundled license file for the applicable Apache-2.0 and CNRI Python 1.6 terms; do not infer the resolved version from this requirements constraint. |

## Native and system components

The production Docker build also installs native/system packages. The following
notices are particularly relevant to functionality exposed through Python wrappers:

- **OpenCV wheel third-party binaries** — in addition to its MIT packaging scripts,
  Apache-2.0 OpenCV code, and bundled LGPL-2.1 FFmpeg, the wheel may include other
  third-party binaries. The upstream project identifies `LICENSE-3RD-PARTY.txt`
  as the complete list; retain and review the copy included with the exact wheel
  rather than assuming FFmpeg is its only bundled third-party component.
- **SpeechRecognition bundled components** — the production-image evidence for
  the current CI image confirms the Linux x86_64 FLAC executable at
  `speech_recognition/flac-linux-x86_64` (SHA-256
  `d24ebe8bd5ccdafc64f522a62ae2fed3fb74011adfeedb3d3deaa6bb4611df84`) and
  collects the separate `LICENSE-FLAC.txt` notice. The FLAC executable is a
  separate GPL-2.0 program; this does not relicense the SpeechRecognition
  library. The wheel also contains platform-specific files for other operating
  systems; their presence does not establish that the Linux service executes
  them. Determine whether/how the executable is conveyed and assess applicable
  GPL source and notice obligations.
- **FFmpeg** — the Debian FFmpeg executable and the FFmpeg libraries bundled in
  the OpenCV wheel are distinct components. For the exact CI image inspected,
  Debian FFmpeg is `5.1.9-0+deb12u1`; its captured build configuration includes
  `--enable-gpl`, `--enable-libx264`, `--enable-libx265`, and
  `--enable-pocketsphinx` (no `--enable-libflac` flag was reported). Its
  linked-library report includes
  `libx264.so.164`, `libx265.so.199`, `libFLAC.so.12`, and
  `libpocketsphinx.so.3`. The `libFLAC` dependency is recorded without
  assuming it was enabled through FFmpeg's external `libflac` option. This
  confirms a GPL-enabled build; the exact legal
  obligations and delivery implications require review of the package notices,
  linked components, and actual distribution model. The OpenCV wheel's bundled
  FFmpeg is identified separately in its third-party notices and must not be
  conflated with the Debian executable.
- **ZBar / libzbar0** — LGPL-2.1. The `pyzbar` Python wrapper is MIT; the native
  shared library has its own LGPL terms.
- **Tesseract OCR** — Apache-2.0. Tesseract uses Leptonica, which is BSD-2-Clause.
  Installed language-data packages are separate artifacts and retain their
  respective notices.
- **PostgreSQL client** — the Debian PostgreSQL client package contains PostgreSQL
  code and third-party components with their respective notices. Consult the
  package's Debian copyright file; do not treat the package as having only one
  uniform license.
- **Debian base image and apt dependencies** — the image includes additional
  operating-system packages, each governed by its own license. Their notices are
  available in the corresponding package copyright files under
  `/usr/share/doc/<package>/copyright`.
- **Historical CI image evidence (2026-12-30, workflow run `52787993943` / CI #1178)** — the matching evidence bundle reports 62 Python distributions, 148 copied Python license files, 0 Python scan errors, 342 Debian packages with 342/342 copyright files copied, 2,312 binary candidates, and 0 total collection errors. The matching SBOM reports 417 SPDX packages and 7,319 CycloneDX components. Both artifacts were generated from image `sha256:42b3d4eb89ce095bfb7d94cdce3e5780db08fef308ad8b2b16088e8ce7813fc6`; their GitHub artifact IDs are `18256882286` (license evidence) and `18257136285` (SBOM). The workflow checkout commit is the PR merge commit `0ecb998a35d97c4bfe7d185f7aceea5544867134`, with PR head `5c6c55661b871ffbcb39c34d436c54017c06ab87`. These observations describe this exact image only and do not establish legal compliance.

## Inventory scope and verification

- The Python table covers the 33 direct requirements currently declared in
  `requirements.txt`; it is not a complete list of transitive Python packages.
- The production-image SBOM generated by CI inventories the resolved image,
  including transitive Python packages and Debian packages. The CI artifact is
  named `relaxbo-container-sbom` and contains SPDX JSON and CycloneDX JSON reports.
  CI generates both reports from the same `relaxbo-ci:pr` image built in that run,
  alongside the license-evidence bundle. Refer to the artifacts from that exact
  workflow run; do not combine reports from different commits or image builds.
- SBOM tools may report `NOASSERTION` when license metadata cannot be concluded.
  That value does not mean that a component is unlicensed; consult the component's
  upstream license and the installed package's copyright files.
- Windows-only launcher/codec files may appear in a Linux image inventory because
  they are included in cross-platform Python distributions. Their presence in an
  inventory does not establish that the Linux service executes them.
- Package versions and the resolved dependency graph can change between builds.
  Re-run the image SBOM and review the corresponding upstream notices when
  dependencies or the Docker base image change.
- GitHub Actions retains both the SBOM and license-evidence artifacts for 90 days.
  These are temporary CI artifacts, not permanent release archives. For every
  release, download both artifacts from the same successful workflow run and
  attach them to that GitHub Release or the approved durable compliance archive
  before they expire. Record the commit SHA, workflow run ID, and image ID with
  the archived evidence.

- The license-evidence artifact includes `system-executables.json` with the exact FFmpeg `-buildconf` output, version output, executable hash, and linked-library report when available. This is the evidence used to distinguish the Debian FFmpeg build from the separately bundled OpenCV FFmpeg.

- The license-evidence artifact includes `debian-package-copyright-audit.json`,
  which matches each installed Debian binary package (including architecture-
  qualified package names) to its expected `/usr/share/doc/<package>/copyright`
  file. It reports source availability and successful copying into the artifact
  separately; a found source whose copy failed is explicitly marked
  `copy_failed`. A missing file is an unresolved review item, not evidence that
  the package is unlicensed.
- The artifact also includes `system-binary-inventory.json`, a bounded scan of
  selected application and OS roots. It records executable-mode files, recognized
  binary signatures, known binary extensions, and selected tool names with paths,
  sizes, and SHA-256 hashes. The scan is a discovery aid, not a guarantee that
  every binary or dynamically loaded component in the image has been found.

This document is a technical inventory aid, not a legal opinion or a certification
of license compliance. Each third-party component remains subject to its own
license and applicable notice requirements.


Historical matching CI evidence (run #1198, run ID `52811312511`, PR head `bebd51a1a4a78e64722884b69d7da33b6032f228`, workflow merge commit `02418f3d5c7506bce6a3637aa7d118685ffb5316`, image `sha256:3b9fdd62866775f630dbd92fb387307c4664d6b6369e210bf9fadca3b82fe01c`): license-evidence artifact `18267240154` (SHA-256 `8bd8c08b657f97473814652f776e51559beb71ffa264ab0b52cb824a60d07645`) and SBOM artifact `18264504420` (SHA-256 `ba8132cc1878b4556ab7a095c129bb9a813eee1c99d08dbd253fcb61457e957e`). The evidence bundle confirms 62 Python distributions, 140 Python license files, CPython 3.12.16 runtime `LICENSE` and provenance manifest, 342/342 Debian copyright files, 2,312 binary candidates, and zero scan/copy errors. The matching raw SBOM has 417 SPDX packages and 7,319 CycloneDX components; 98 `licenseDeclared` fields are `NOASSERTION`, 329 `licenseConcluded` fields are absent or `NOASSERTION`, and 10 packages have both fields unresolved. These values remain open for upstream review and are not evidence that components are unlicensed. This is an inventory of the tested CI image, not proof of complete binary discovery or legal compliance.

The CI #1178 unresolved-record review is documented in [`LICENSE_REVIEW_MATRIX.md`](./LICENSE_REVIEW_MATRIX.md#sbom-noassertion-triage--ci-1178). In brief: six repeated `Simple Launcher` CPE records map to Windows launchers vendored under pip/distlib (not six independent packages); `flac-win32` maps to SpeechRecognition's bundled Windows executable and the captured `LICENSE-FLAC.txt` contains GPL version 2; OpenCV FFmpeg `5.1.4` is a separate bundled build whose exact wheel notice includes LGPL 2.1 text; Python 3.12.16 now has a captured runtime `LICENSE` and provenance manifest from CI #1198 (the raw SBOM `NOASSERTION` values remain); and `relaxbo-ci` is the scanned container subject, not a third-party dependency. The raw SBOM's `NOASSERTION` values remain unchanged and are not evidence that a component is unlicensed.

## Required legal review before claiming full compliance

The inventory above is not a compliance approval. In particular, the following
items require review against the exact artifacts in the deployed image and the
way RelaxBo is delivered to users or service providers:

- **LGPL components** — review the applicable notices and relinking/replacement
  requirements for python-telegram-bot, chardet, ZBar/libzbar, and any LGPL
  libraries bundled by OpenCV. Confirm the exact versions and preserve their
  license texts and copyright notices.
- **SpeechRecognition bundled FLAC executables** — the production image contains
  `speech_recognition/flac-linux-x86`, `flac-linux-x86_64`, `flac-mac`, and
  `flac-win32.exe`. Their SHA-256 values in that order are
  `14e524f8c026a8ed75cfb1a64f84f21c82674596835d968156c879c9f3f593c8`,
  `d24ebe8bd5ccdafc64f522a62ae2fed3fb74011adfeedb3d3deaa6bb4611df84`,
  `d8bc906291f3d102465a6fdd9cd7c9a08398b03b0f23c6fe270640567b38a3a1`, and
  `0fcc96b4c0dc7990ab0c39dbfbc82faed366c5888f0f4a33f464ea3b79b7f085`.
  The separate `LICENSE-FLAC.txt` is collected. The SBOM's `flac-win32` entry
  maps to `speech_recognition/flac-win32.exe`; it is a bundled Windows binary,
  not an unidentified standalone package. The Linux x86_64 executable is the
  platform-relevant binary for this image; the other platform files remain
  included cross-platform assets. Review GPL-2.0 notice/source obligations for
  the actual conveyance model. SpeechRecognition's BSD license does not replace
  the separate FLAC license.