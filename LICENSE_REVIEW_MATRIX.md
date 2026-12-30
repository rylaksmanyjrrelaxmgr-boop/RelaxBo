# License Review Matrix

**Status: technical review in progress — not a legal approval.**

This matrix tracks the direct requirements in `requirements.txt` and the native components installed by the production Dockerfile. License identifiers below reproduce the current identifications in `THIRD_PARTY_NOTICES.md`; they are not independent legal conclusions. A pinned requirement is not proof of the version resolved in every image. Use the matching CI evidence and SBOM for each release.

CI #1172 evidence resolves all 33 direct requirements from `requirements.txt` inside the exact production image. All 33 matching distributions were found and at least one associated license file was collected for each (148 Python license files across 62 distributions total). The resolved `regex` version is `2026.12.32` (the requirement remains a floating lower bound). This confirms image presence and evidence collection, not that each notice has been legally reviewed or that all transitive/native subcomponents are covered.

## Direct Python requirements

| Component | Requirement | Currently identified license | Review status / next action |
|---|---:|---|---|
| python-telegram-bot | 22.8 | LGPL-3.0-only (selected library license) | Upstream v22.8 docs identify LGPL-3 for the library and state applications using it need not themselves be LGPL. Preserve upstream notices; reassess if modifying or redistributing the library itself. |
| python-dotenv | 1.0.1 | BSD-3-Clause | CI #1172 confirms image presence and collected license evidence; verify the complete notice text and required attribution. |
| nest-asyncio | 1.6.0 | BSD | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| cachetools | 5.5.0 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| psutil | 6.1.0 | BSD-3-Clause | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| cryptography | 43.0.3 | Apache-2.0 OR BSD-3-Clause | CI #1172 confirms the distribution and captured `LICENSE`, `LICENSE.APACHE`, and `LICENSE.BSD`; verify the applicable selected license and preserve the corresponding notice. |
| asyncpg | 0.32.0 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| asyncmy | 0.3.0 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| aiosqlite | 0.20.0 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| aiohttp | 3.10.10 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| aiofiles | 24.1.0 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| requests | 2.32.3 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| urllib3 | 2.2.3 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| chardet | 5.2.0 | LGPL-2.1-or-later | **Open — copyleft review.** Confirm exact license text and applicable obligations. |
| charset-normalizer | 3.4.0 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| python-multipart | 0.0.17 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| Pillow | 13.0.0 | MIT-CMU | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| qrcode | 8.0 | BSD | CI #1172 confirms image presence and collected license evidence; verify the complete notice text and required attribution. |
| opencv-python-headless | 4.10.0.84 | MIT wrapper; Apache-2.0 OpenCV | **Open — bundled components.** Review the exact wheel's `LICENSE-3RD-PARTY.txt`, bundled binaries and notices separately. |
| pytesseract | 0.3.13 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| pyzbar | 0.1.9 | MIT | **Open — native linkage.** Review the separate LGPL-2.1 ZBar library. |
| SpeechRecognition | 3.10.4 | BSD-3-Clause | **Open — bundled files.** CI #1172 confirms all four platform FLAC executables and `LICENSE-FLAC.txt` are present in the production image; review their separate GPL-2.0 obligations and determine what is conveyed to recipients. |
| pydub | 0.25.1 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| pandas | 2.2.3 | BSD-3-Clause | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| openpyxl | 3.1.5 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| plotly | 5.24.1 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| reportlab | 4.2.5 | BSD | Pending: verify exact release license file and notices. |
| markdown | 3.7 | BSD-3-Clause | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| bleach | 6.1.0 | Apache-2.0 | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| jinja2 | 3.1.4 | BSD | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| deep-translator | 1.11.4 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
| python-whois | 0.9.5 | MIT | CI #1172 confirms this distribution is present in the production image and its license evidence was collected; review the full upstream license text and preserve all required attribution/notice terms. |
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

Latest verified image evidence: CI #1172, PR head `0140032695e9a6436fd5ffe222b702e161a92488`, GitHub PR merge commit used by the workflow `2abf7044e42db68203acb5b3cce1c9b2c03f075a`, run `52784352236`, image `sha256:2be5c8f98a9bc0a4622ab5991056ae8140ce5128b779e1b2f3edea38030ed95e`. The merge commit is the expected `pull_request` workflow checkout (`github.sha`), not a mismatch with the PR head. Matching artifacts from the same run: license evidence ID `18255696691` (SHA-256 `62edc8ec424bac72c7883692097153cd783c6c042c70a42deb84a4dd01ce8324`) and SBOM ID `18255965908` (SHA-256 `a209b53e23f64d3a7b7a3e1a9fe0103e7f77a7a74bb892051ee6e169e37268ee`); both expire 2027-03-30. The evidence collector found 62 Python distributions (148 license files), all 342 Debian copyright files, and 2,312 binary candidates, with zero scan/copy errors. FFmpeg and Tesseract version/build-configuration commands returned code 0. The SBOM reports 417 SPDX packages and 7,319 CycloneDX components; 98 declared licenses are `NOASSERTION`, 329 conclusions are absent or `NOASSERTION`, and 10 packages have both fields unresolved. These metadata values require upstream review; they do not mean those components are unlicensed. The two FFmpeg entries remain distinct: Debian FFmpeg `5.1.9-0+deb12u1` and OpenCV-associated FFmpeg `5.1.4`.


## Deployment and delivery model — technical observations

Read-only deployment inspection on 2026-12-30 found the active Render web service is configured with the Docker runtime and `./Dockerfile`; its latest live deploy at inspection time was commit `11d345eef9863fef3f0f3e7e0c9b2a714b70da21`. This matches the runtime family audited by the CI Docker build. No deployment was triggered by this review.

**Configuration drift to resolve separately:** the repository's current `render.yaml` declares `env: python` and a Python `buildCommand`, while the active Render service reports `env: docker` and `dockerfilePath: ./Dockerfile`. Do not assume a future Blueprint sync is harmless; review its plan before approving any infrastructure change. This audit did not edit `render.yaml` or Render settings.

The repository README documents source installation with `pip install -r requirements.txt` and `python bot.py`. No GitHub Release assets or Docker image-publish workflow were found in the inspected repository paths/search. This supports—but does not prove—the working assumption that the service is operated as hosted software rather than distributing its production Docker image to end users. Confirm separately whether any customers, contractors, or other recipients receive Docker images, executable bundles, or copies of the deployed application. Hosting the bot for Telegram users is not the same factual scenario as delivering the image to them; the applicable legal consequences require counsel's review.

## Release evidence and acceptance gates

For every release candidate, retain the matching SBOM and license-evidence artifact and record the image/commit identity. CI uploads both from the same production image and workflow run with a 90-day GitHub Actions retention period. Before expiry, archive both artifacts from that exact run in the GitHub Release or approved durable compliance archive. Do not reuse evidence from a different commit or image.

A row may be marked **reviewed** only when the exact resolved component/version is identified, the upstream license text and notices are checked, required notices are included, and any applicable source/relinking or other distribution requirements are addressed. Missing metadata, `NOASSERTION`, missing files, and copy failures remain unresolved; they do not establish that a component is unlicensed.

The service's delivery model matters. Assess separately what is conveyed to customers, administrators, hosting providers, or other recipients versus what is only operated as a hosted service. Obtain qualified legal review for unresolved GPL/LGPL and distribution questions before making a compliance claim.

**No compliance certification is made by this matrix.** This is a tracking document for technical evidence and legal review.
