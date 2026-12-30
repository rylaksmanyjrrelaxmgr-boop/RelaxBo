# License Review Matrix

**Status: technical review in progress — not a legal approval.**

This matrix tracks the direct requirements in `requirements.txt` and the native components installed by the production Dockerfile. License identifiers below reproduce the current identifications in `THIRD_PARTY_NOTICES.md`; they are not independent legal conclusions. A pinned requirement is not proof of the version resolved in every image. Use the matching CI evidence and SBOM for each release.

CI #1167 evidence resolves all 33 direct requirements from `requirements.txt` inside the exact production image. All 33 matching distributions were found and at least one associated license file was collected for each (148 Python license files across 62 distributions total). The resolved `regex` version is `2026.12.32` (the requirement remains a floating lower bound). This confirms image presence and evidence collection, not that each notice has been legally reviewed or that all transitive/native subcomponents are covered.

## Direct Python requirements

| Component | Requirement | Currently identified license | Review status / next action |
|---|---:|---|---|
| python-telegram-bot | 22.8 | LGPL-3.0-only (selected library license) | Upstream v22.8 docs identify LGPL-3 for the library and state applications using it need not themselves be LGPL. Preserve upstream notices; reassess if modifying or redistributing the library itself. |
| python-dotenv | 1.0.1 | BSD-3-Clause | Image distribution and license file captured in CI #1167; verify the complete notice text and required attribution. |
| nest-asyncio | 1.6.0 | BSD | Pending: verify exact image metadata and preserve notice. |
| cachetools | 5.5.0 | MIT | Pending: verify exact image metadata and preserve notice. |
| psutil | 6.1.0 | BSD-3-Clause | Pending: verify exact image metadata and preserve notice. |
| cryptography | 43.0.3 | Apache-2.0 OR BSD-3-Clause | CI #1167 captured `LICENSE`, `LICENSE.APACHE`, and `LICENSE.BSD`; verify the applicable selected license and preserve the corresponding notice. |
| asyncpg | 0.32.0 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| asyncmy | 0.3.0 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| aiosqlite | 0.20.0 | MIT | Pending: verify exact image metadata and preserve notice. |
| aiohttp | 3.10.10 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| aiofiles | 24.1.0 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| requests | 2.32.3 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| urllib3 | 2.2.3 | MIT | Pending: verify exact image metadata and preserve notice. |
| chardet | 5.2.0 | LGPL-2.1-or-later | **Open — copyleft review.** Confirm exact license text and applicable obligations. |
| charset-normalizer | 3.4.0 | MIT | Pending: verify exact image metadata and preserve notice. |
| python-multipart | 0.0.17 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| Pillow | 13.0.0 | MIT-CMU | Pending: verify exact image metadata and preserve notice. |
| qrcode | 8.0 | BSD | Image distribution and license file captured in CI #1167; verify the complete notice text and required attribution. |
| opencv-python-headless | 4.10.0.84 | MIT wrapper; Apache-2.0 OpenCV | **Open — bundled components.** Review the exact wheel's `LICENSE-3RD-PARTY.txt`, bundled binaries and notices separately. |
| pytesseract | 0.3.13 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| pyzbar | 0.1.9 | MIT | **Open — native linkage.** Review the separate LGPL-2.1 ZBar library. |
| SpeechRecognition | 3.10.4 | BSD-3-Clause | **Open — bundled files.** Determine whether FLAC executables and other bundled assets are present in the production image; review their separate licenses. |
| pydub | 0.25.1 | MIT | Pending: verify exact image metadata and preserve notice. |
| pandas | 2.2.3 | BSD-3-Clause | Pending: verify exact image metadata and preserve notice. |
| openpyxl | 3.1.5 | MIT | Pending: verify exact image metadata and preserve notice. |
| plotly | 5.24.1 | MIT | Pending: verify exact image metadata and preserve notice. |
| reportlab | 4.2.5 | BSD | Pending: verify exact release license file and notices. |
| markdown | 3.7 | BSD-3-Clause | Pending: verify exact image metadata and preserve notice. |
| bleach | 6.1.0 | Apache-2.0 | Pending: verify exact image metadata and preserve notice. |
| jinja2 | 3.1.4 | BSD | Pending: verify exact image metadata and preserve notice. |
| deep-translator | 1.11.4 | MIT | Pending: verify exact image metadata and preserve notice. |
| python-whois | 0.9.5 | MIT | Pending: verify exact image metadata and preserve notice. |
| regex | >=2024.5.15 (image resolved: 2026.12.32) | Apache-2.0 AND CNRI-Python | **Open — floating requirement.** Exact image version and `LICENSE.txt` captured; review both license terms for this build and consider pinning for reproducible future reviews. |

## Native and operating-system components

| Component | Current identification / evidence target | Review status / next action |
|---|---|---|
| Debian FFmpeg | Observed image: `5.1.9-0+deb12u1`; `ffmpeg -buildconf` records `--enable-gpl`, `--enable-libx264`, `--enable-libx265`, and `--enable-pocketsphinx` (no `--enable-libflac` flag was reported). The executable's `ldd` output includes `libx264.so.164`, `libx265.so.199`, `libFLAC.so.12`, and `libpocketsphinx.so.3`; the `libFLAC` dependency is recorded without assuming it is enabled through FFmpeg's external `libflac` option. | **Open — high priority.** The exact image evidence confirms a GPL-enabled build and linked GPL-identified codec libraries. Legal review must determine applicable binary/source and notice obligations for the actual delivery model. |
| OpenCV bundled FFmpeg and other third-party binaries | Exact wheel `opencv-python-headless 4.10.0.84`; `LICENSE-3RD-PARTY.txt` collected. Image inventory detects `cv2.abi3.so` and bundled `opencv_python_headless.libs/libavcodec-9aae324f.so.59.37.100` (plus other native libraries). | **Open — high priority.** Inventory confirms bundled native binaries; review every applicable entry and notice in the exact wheel's third-party license file. |
| ZBar / `libzbar0` | LGPL-2.1 native library | **Open — copyleft review.** Preserve notices and assess how the native library is linked/used and delivered. |
| SpeechRecognition bundled FLAC executables | The production image contains `speech_recognition/flac-linux-x86`, `flac-linux-x86_64`, `flac-mac`, and `flac-win32.exe`; SHA-256 values respectively `14e524f8c026a8ed75cfb1a64f84f21c82674596835d968156c879c9f3f593c8`, `d24ebe8bd5ccdafc64f522a62ae2fed3fb74011adfeedb3d3deaa6bb4611df84`, `d8bc906291f3d102465a6fdd9cd7c9a08398b03b0f23c6fe270640567b38a3a1`, and `0fcc96b4c0dc7990ab0c39dbfbc82faed366c5888f0f4a33f464ea3b79b7f085`. `LICENSE-FLAC.txt` is collected. SBOM `flac-win32` maps to `/usr/local/lib/python3.12/site-packages/speech_recognition/flac-win32.exe`. | **Open — GPL-2.0 review.** All four platform executables are present in the image; Linux x86_64 is the platform-relevant binary, while macOS/Windows files are bundled cross-platform assets. Determine what is conveyed to recipients and assess applicable GPL source and notice obligations. |
| Tesseract and Leptonica | Apache-2.0 and BSD-2-Clause respectively | Pending: match installed package versions and Debian copyright files. |
| Tesseract language data | Separate language-data packages | Pending: review each installed package's copyright metadata and upstream terms. |
| PostgreSQL client 18 | Debian package with multiple upstream components/notices | Pending: review exact package copyright file and bundled components. |
| Debian base image and apt packages | Latest CI image evidence: 342/342 installed Debian packages matched and their copyright files copied; 0 missing and 0 copy failures. | **Open — broad inventory.** All package notice files were collected; review the individual multi-license copyright texts and resolve applicable obligations. |
| Fonts, icons, images, model/data files, copied snippets | Not fully represented by Python dependency metadata | **Open — asset provenance.** Record origin, owner, license/permission and required attribution for each distributed asset. |

Latest verified image evidence: CI #1171, PR head `5a7b75b915930a87ae4d0eca66b02f6fecac008e`, run `52783504456`, image `sha256:d27426dfe24ba4e0d3e32f907ec90e3d2054ece6c938cbd4611f5449a4b62bbf`. Matching artifacts from the same run: license evidence ID `18255275517` (SHA-256 `bc02399acaace38f2d19078e6639fb78c90cb86eefe3ca2cb8496a4096ea28df`) and SBOM ID `18253283891` (SHA-256 `965dcc601d0a913b42fd874cc3e6daa6a1ad41c37e81981e0c6651ee2ce7806d`); both expire 2027-03-30. The evidence collector found 62 Python distributions (148 license files), all 342 Debian copyright files, and 2,312 binary candidates, with zero recorded scan/copy errors. FFmpeg version/build configuration and Tesseract version commands returned code 0. The SBOM reports 417 SPDX packages and 7,319 CycloneDX components; 98 SPDX packages have `licenseDeclared=NOASSERTION`, 329 have `licenseConcluded` absent or `NOASSERTION`, and 10 have both fields unresolved. For the 33 direct requirements, each has at least one license field identified in SPDX; 30 have `licenseConcluded=NOASSERTION`. The remaining three (`aiosqlite`, `urllib3`, and `jinja2`) have `licenseDeclared=NOASSERTION` but `licenseConcluded` values of MIT, MIT, and BSD-3-Clause respectively. These metadata fields still require manual review against the collected upstream license files and do not constitute legal conclusions. The SBOM contains separate FFmpeg entries (Debian FFmpeg `5.1.9-0+deb12u1` and an OpenCV-associated FFmpeg `5.1.4` entry), which must not be conflated. Debian FFmpeg `5.1.9-0+deb12u1` is a GPL-enabled build with `--enable-libx264`, `--enable-libx265`, and `--enable-pocketsphinx`; its captured build configuration does not include `--enable-libflac`.

## Release evidence and acceptance gates

For every release candidate, retain the matching SBOM and license-evidence artifact and record the image/commit identity. CI uploads both from the same production image and workflow run with a 90-day GitHub Actions retention period. Before expiry, archive both artifacts from that exact run in the GitHub Release or approved durable compliance archive. Do not reuse evidence from a different commit or image.

A row may be marked **reviewed** only when the exact resolved component/version is identified, the upstream license text and notices are checked, required notices are included, and any applicable source/relinking or other distribution requirements are addressed. Missing metadata, `NOASSERTION`, missing files, and copy failures remain unresolved; they do not establish that a component is unlicensed.

The service's delivery model matters. Assess separately what is conveyed to customers, administrators, hosting providers, or other recipients versus what is only operated as a hosted service. Obtain qualified legal review for unresolved GPL/LGPL and distribution questions before making a compliance claim.

**No compliance certification is made by this matrix.** This is a tracking document for technical evidence and legal review.
