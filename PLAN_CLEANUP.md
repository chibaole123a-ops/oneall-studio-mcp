# OneAll Studio v17 — Bản Thiết Kế Chốt Cuối (2 Lớp Độc Lập · 1 Luồng 5 Bước · 1 Skill Duy Nhất)

> **Kiến trúc tổng thể:**
> - **LỚP 1 — MCP Server = Máy Trạm Dựng Phim Trên Mây (`$0` Cloudflare Worker + R2 + GitHub Actions):** Trung tính, cố định, cung cấp **100% công nghệ base gốc từ nhà phát triển** + công cụ thực thi sạch (như AI Agent chạy trên máy local). Cách AI thao tác phụ thuộc vào trí thông minh của AI — AI càng thông minh càng phát huy không giới hạn.
> - **LỚP 2 — 1 File Skill Duy Nhất (`studio_seed/skills/oneall-studio/SKILL.md`):** Tách biệt hoàn toàn khỏi code MCP; hướng dẫn **1 luồng 5 bước duy nhất** (đối chiếu chuẩn Hollywood Post-Production, Vox/Johnny Harris/Kurzgesagt, Anthropic Agent Skills 2025–2026, và Grounded Visual Critique).

---

## 1. LỚP 1 — KẾ HOẠCH DỌN SÂU TẬN GỐC & NÂNG CẤP CÔNG CỤ MÁY TRẠM

### 1.1. Xóa sạch tài liệu cũ, kế hoạch cũ & 4 skill chồng chéo
- **Xóa vĩnh viễn:**
  - `docs/archive/` *(10 file `PLAN.md` → `PLAN_V12.md`, ~230 KB)*
  - `PLAN_V13.md` *(45 KB)*
  - `docs/DECISIONS.md` *(19 KB)*
  - `docs/SKILLS_AUTHORING.md` *(2 KB)*
  - 4 skill cũ trong `studio_seed/skills/`: `workflow-and-script/`, `directing-and-script/`, `visual-engine/`, `media-audio-sandbox/`
- **Giữ & viết gọn sạch:**
  - `AGENTS.md` *(ngắn gọn < 60 dòng: quy tắc workspace local + hạ tầng Cloudflare & GitHub Actions)*
  - `STATUS.md` *(1 trang trạng thái vận hành thực tế)*
  - `docs/SETUP_AND_CONNECT.md` *(cập nhật chuẩn Cloudflare Worker + R2 + GitHub Actions)*
  - `studio_seed/skills/oneall-studio/SKILL.md` *(DUY NHẤT 1 skill)* + `studio_seed/skills/index.json`

### 1.2. Cắt sạch tầng Modal cũ — Thuần 100% Cloudflare Worker + R2 + GitHub Actions (`$0`)
- **Xóa vĩnh viễn:**
  - `modal_studio/app.py` *(538L)*, `modal_studio/resources.py` *(117L)*, `modal_studio/workers/studio_sandbox.py` *(233L)*
  - `gateway/src/modal_client.ts` *(156L)*, `gateway/src/budget.ts` *(98L)*
  - `scripts/sync_brain.py`, `scripts/configure_secrets.py`, `scripts/e2e_live.py`
- **Làm sạch code vận hành:**
  - Gỡ toàn bộ `import modal`, `@app.function`, `modal.Image`, `projects_vol` shim trong `studio_media.py`, `studio_visual.py`, `runner_cli.py`, `config.py`.
  - Gỡ nhánh `COMPUTE_BACKEND === "modal"` và `$25 budget cap` / `allow_budget_override` trong `gateway/src/mcp_server.ts`, `index.ts`, `types.ts`, `schemas.ts`, `cloudflare.config.ts`.
  - Giữ các script đang sống: `scripts/check.ps1`, `scripts/sync_brain_r2.py`, `scripts/sync_github_secrets.py`, `scripts/generate_seed_assets.py`.

### 1.3. Giữ 100% Công Nghệ Base Gốc & Cắt 23 Wrapper `@primitives` Thừa (34 → 10 module hạ tầng)
- **Giữ NGUYÊN 100% thư viện gốc trong `package.json` & Python stack:**
  - *Visual / Node:* `remotion@4.0.550` + toàn bộ `@remotion/*`, `react@18.3`, `tailwindcss@4.3`, `three@0.170` + `@react-three/fiber` + `@react-three/drei` + `@react-three/postprocessing`, `maplibre-gl@6.23`, `world-atlas`, `topojson-client`, `d3@7.9`, `echarts@6.1`, `matter-js`, `roughjs`, `flubber`, `gsap`, `katex`, `shiki`, `codehike`, `lucide-react`, `lottie-web`, `@rive-app/canvas`, `playwright-core`.
  - *Audio / Vision / Media / Sandbox:* `VieNeu-TTS`, `Kokoro-ONNX`, `faster-whisper`, `aubio`, `DeepFilterNet`, `Pedalboard`, `FFmpeg`, `Rhubarb Lip Sync`, `BiRefNet`/`rembg`, `Depth-Anything-V2`, `vtracer`, `OpenCV`, `MediaPipe`, `scenedetect`, `yt-dlp`, `searoute`, `D2`, **Python/Shell Sandbox mở** (cài tự do `manim`, `matplotlib`…), tìm báo chí/web/chụp web 2×, Stock Video/Image/Music/SFX/3D CC0, `providers.json`.
- **Xóa 23 file wrapper `@primitives` trùng chức năng (~5.600 dòng TSX):**
  `ArtCraft2D.tsx`, `AutoFitText.tsx`, `CameraRig.tsx`, `CameraStage2D.tsx`, `CanvasField2D.tsx`, `CinemaMotion.ts`, `CinemaPolish.ts`, `DraftingPrimitives.tsx`, `EasingSpring.ts`, `EditorialLayers.tsx`, `EditorialPlates.tsx`, `InfiniteCanvas.tsx`, `KineticNumbers.tsx`, `MediaHarmonizer.tsx`, `ModelRig3D.tsx`, `MorphPath.tsx`, `OrganicWipes.tsx`, `PhysicsUtils.ts` *(inline seeded RNG vào `Globe3D.tsx`)*, `ShaderAtmosphere.tsx`, `SmartCallouts.tsx`, `StudioLighting3D.tsx`, `SvgStage.tsx`, `WorldStage.tsx`.
- **Chỉ giữ 10 cầu nối hạ tầng thiết yếu** *(những thứ thư viện gốc không tự có trên headless song song)*:
  `ContinuityTrack.tsx` + `Transitions.tsx` (gọn sạch, gỡ `OrganicWipes`), `DeterministicMap.tsx` + `GeoUtils.ts`, `Globe3D.tsx` + `Cinema3D.tsx`, `SyncedCaptions.tsx` + `WhisperSync.ts` + `SafeZone.tsx`, `ParallaxPhoto25D.tsx`, `BeatSync.ts`.

### 1.4. Tinh gọn Bề Mặt MCP (`charter.ts`, `schemas.ts`, `preview_frames`) + 2 Tiện Ích Hệ Thống + 3 Sửa Lỗi Kỹ Thuật
- **`gateway/src/charter.ts` & `schemas.ts`:** Hoàn toàn trung tính (mô tả máy trạm & công nghệ gốc, không nhồi quy trình đạo diễn vào Charter/tool descriptions), trỏ thẳng vào 1 Skill duy nhất `oneall-studio/SKILL.md`.
- **`preview_frames` rút từ 12 mode → đúng 3 mode rõ nghĩa** (xóa ~1.000 dòng code legacy của 9 mode cũ):
  1. `lookdev` — render thử riêng 1 cảnh/component đồ họa ở 720p.
  2. `av_review` — duyệt toàn bộ timeline ghép sóng âm HOẶC zoom sát bất kỳ đoạn nào (`start_s`, `duration_s`, `sample_fps`, `include_audio`).
  3. `motion_burst` — chụp liên tiếp nhiều frame sát nhau tại 1 thời điểm để soi độ mượt chuyển động/chuyển cảnh.
- **2 công cụ hệ thống `$0` hỗ trợ đúng quy trình:**
  1. **`storyboard_board.jpg`** *(tích hợp trong `project_workspace(action="inspect_image_grid", path="storyboard")` và/hoặc `timeline_otio(action="storyboard_board")`):* tự đọc bảng `#1 → #N` trong `storyboard.md`, ghép thành lưới trực quan theo **đúng thứ tự `#1 → #N`** kèm ảnh thật / frame video và nhãn màu **`ĐÃ CÓ`** / **`CHƯA CÓ`** / **`ĐỒ HỌA`** + lời thoại từng cảnh.
  2. **`timeline_master.md`** *(tự sinh song song với `scenes_src/_cues.ts` ngay sau Whisper / `detect_beats_and_drops`):* trải toàn bộ lời thoại, mốc giây & mốc frame từng câu–từng từ, khoảng lặng và nhịp beat thành **1 mạch Timeline duy nhất** từ `00.00s` tới giây cuối.
- **3 sửa lỗi / tối ưu kỹ thuật cốt lõi:**
  1. **Chặn lỗi fallback giọng VieNeu → `"Adam bựa"`** (`modal_studio/engines/mastering.py`): luôn fallback an toàn về `"Trúc Ly"` và trả về `voice_fallback_warning` nếu tên giọng không tồn tại.
  2. **Hậu xử lý chống trôi/đè mốc Whisper (`monotonic, 0-overlap`)** khi sinh `_cues.ts` & `timeline_master.md` (tránh lỗi từ trùng mốc hoặc lệch khung hình cuối).
  3. **Bật nhánh fast-path `-c:v copy` trong `assemble_and_master`**: khi đầu vào là 1 clip CRF-16 sạch (không LUT, không burn ASS, không cần thêm grain) → rút thời gian `finalize` từ ~4 phút xuống **~45 giây**.

---

## 2. LỚP 2 — 1 FILE SKILL DUY NHẤT (`studio_seed/skills/oneall-studio/SKILL.md`)

> ~120–150 dòng ngắn gọn, trong suốt, ngôn ngữ tự nhiên (không tường thuật ngữ học thuật, không luật cấm thể loại, không áp lực chạy speed-run).

### Phần A — Bản Đồ Máy Trạm & 4 Quy Ước Môi Trường (~25 dòng)
- Danh sách phẳng 100% công nghệ base gốc cài sẵn (AI nhìn tên thư viện gốc là tự biết dùng ngay) + 6 cầu nối tùy chọn trong `@primitives`.
- 4 quy ước kỹ thuật bắt buộc của môi trường cloud: `assets/` + `staticFile()`, deterministic `useCurrentFrame()`, mốc thời gian `_cues.ts` / `timeline_master.md`, và `job_status(wait_seconds=45)`.

### Phần B — 1 Luồng Vận Hành 5 Bước Duy Nhất (Chuẩn Studio Thực Tế)

1. **Bước 1 — Nghiên cứu, Chốt Kiểu Dựng & Viết Trọn Lời Đọc:**
   - Phân tích chủ đề → search báo chí mới nhất + **xem tận mắt** ảnh/video thực tế của sự kiện + nắm xu hướng khán giả *(AI tự nhớ trong context, không đẻ file trung gian thừa)*. *(Với dự án footage/nhạc có sẵn của người dùng: xem & nghe kỹ chất liệu gốc trước.)*
   - Chốt **Định hướng tổng thể**: *Mục đích video · Góc kể chuyện đắt giá (không tóm tắt Wikipedia) · Kiểu dựng & Phong cách dựng tổng thể* (bay bản đồ 3D liền mạch, tài liệu báo chí sắc nét, điện ảnh trầm lắng, 100% hoạt hình/đồ họa 2D–3D, cắt ghép footage, MV không lời…).
   - **Viết luôn trọn vẹn nội dung lời đọc** ăn khớp ngay từ câu đầu với mục đích & kiểu dựng đã chọn *(hoặc mạch cảm xúc & nhịp nhạc nếu không lời)*.

2. **Bước 2 — Storyboard (`storyboard.md` + `storyboard_board.jpg` `#1 → #N`) — *Chưa code, chưa thu âm*:**
   - Ghi 4 dòng định hướng/phong cách đã chốt ở đầu `storyboard.md`, rồi đưa toàn bộ lời đọc lên 1 bảng `#1 → #N` *(Số cảnh · Lời đọc · Ý đồ cảnh & cách nối · Tư liệu `[ĐÃ CÓ]` / `[CHƯA CÓ]` / `[ĐỒ HỌA]`)*.
   - Tải sẵn vào `assets/` các tư liệu **hình ảnh / clip / báo chí / 3D** cần dùng (thiếu thì tìm bổ sung ngay cho hết nhãn `[CHƯA CÓ]`; với hoạt hình/đồ họa toàn bộ thì đánh nhãn `[ĐỒ HỌA]` mô tả cụ thể từng cảnh).
   - Mở xem **`storyboard_board.jpg`** để nhìn toàn cục đúng thứ tự `#1 → #N` + chạy **Radio Cut Test** (`lint_script` đọc trơn toàn bộ lời đọc): kiểm tra mạch kể có cuốn chỉ bằng âm thanh không, mỗi đoạn có điểm neo hình ảnh và khoảng nghỉ tự nhiên chưa, ảnh có khớp lời không, thứ tự có liền mạch không → **chỉnh sửa 2 chiều & CHỐT LỜI THOẠI HOÀN CHỈNH**.

3. **Bước 3 — Khóa Xương Sống Thời Gian → 1 Mạch Timeline Duy Nhất (`timeline_master.md` + `_cues.ts`):**
   - Chọn **xương sống thời gian phù hợp nhất với thể loại** (không ép cứng mọi video phải có lời đọc):
     - *Video có lời đọc:* chọn giọng đúng tông (`list_voices`, xác minh giọng thực tế), đặt khoảng nghỉ có chủ đích (`pause_after_s`) → TTS + **Whisper** (hậu xử lý monotonic 0-overlap).
     - *Video âm nhạc dẫn dắt (MV / Quảng cáo / Visual Art):* chọn bài nhạc chủ đạo → **Aubio** (`detect_beats_and_drops`) lấy mốc Beat & Drop.
     - *Video từ footage quay sẵn (Vlog / Podcast / Talking Head / Tutorial):* tách khoảnh khắc từ clip gốc (`inspect_video` + `align_whisper` / `cut_silences`).
   - Tất cả đều đổ về **1 Mạch Timeline Duy Nhất (`timeline_master.md` + `_cues.ts`)** từ `00.00s → hết phim`.

4. **Bước 4 — Dựng Hình Tới Picture Lock → Spotting & Mix Âm Thanh → Trau Chuốt Trên Timeline (như Editor CapCut):**
   - **4A — Dựng hình & Chỉnh hình tới Picture Lock:** Khóa bảng màu/font/ánh sáng/grain đồng nhất vào `_theme.ts` (tránh lệch phong cách giữa các cảnh). Đưa tư liệu đã chọn vào đúng mốc thời gian, cắt gọt, và tự do code đồ họa / bản đồ / 3D / hoạt hình / chuyển cảnh / phụ đề bằng 100% công nghệ gốc khớp chính xác từng từ trong `_cues.ts` *(cảnh đồ họa khó có thể soi nhanh bằng `lookdev` 720p ngay lúc code)*.
   - **4B — Spotting Âm Thanh & Mix Hoàn Chỉnh (`audio/master_mix.wav`):** Theo đúng chuẩn phòng dựng chuyên nghiệp, khi hình ảnh & điểm cắt đã rõ từng giây, AI làm nhịp **Spotting** dọc theo toàn bộ timeline: chủ động chọn **nhạc nền** (điểm vào, cao trào, khoảng im lặng `silence_windows`) + **Foley / âm thanh không gian** + **SFX khớp đúng từng cú chuyển cảnh, cú bay, cú bật chữ/số** → gọi **`mix_master_audio`** xuất `audio/master_mix.wav` + soi `audio_chart.jpg`.
   - **4C — Kéo Playhead Soi & Trau Chuốt Bằng Quan Sát Trần Trụi 2 Bước:** Gọi **`av_review`** (toàn bài + zoom sát các đoạn yếu `start_s`/`duration_s`) và **`motion_burst`** (tại vết chuyển cảnh/cú bay):
     - *Bước 1 (Quan sát trần trụi):* Ghi nhận đúng thứ mắt nhìn thấy trên từng khung hình (vật thể thật sự hiện, vùng trống, chữ đè/lặp, độ thô sơ, sóng âm) — cấm bào chữa bằng ý định ban đầu.
     - *Bước 2 (Sửa sâu thật sự):* Đối chiếu bằng mắt khán giả khó tính — chỉnh chi tiết cả hình lẫn tiếng cho tới khi từng đoạn trên Timeline thực sự mượt và đạt đẳng cấp chuyên nghiệp.

5. **Bước 5 — Kiểm Định Kỹ Thuật & Render Xuất Bản (`$0`):**
   - `preflight` sạch lỗi → `render_scenes(resolution="final_1080p", auto_assemble=true)` (Matrix 6 luồng CPU + ghép nhanh `-c:v copy` với `audio/master_mix.wav`) → xem lại `contact_sheet.jpg` & `audio_chart.jpg` của chính `final.mp4` cuối cùng → `publish`.

---

## 3. LỘ TRÌNH TRIỂN KHAI & KIỂM CHỨNG

1. **Dọn sạch tài liệu, 4 skill cũ & toàn bộ tầng Modal cũ.**
2. **Dọn sâu `@primitives` (34 → 10) & `preview_frames` (12 → 3)** + thêm 2 tiện ích hệ thống **`storyboard_board.jpg`** & **`timeline_master.md`** (với hậu xử lý Whisper monotonic 0-overlap) + sửa lỗi giọng `"Adam bựa"` + bật fast-path **`-c:v copy`** cho `finalize`.
3. **Viết lại Lớp 1 (`charter.ts`, `schemas.ts`, `mcp_server.ts`, `github_backend.ts`)** trung tính, sạch sẽ + viết **Lớp 2 (`studio_seed/skills/oneall-studio/SKILL.md` + `index.json`)**.
4. **Cập nhật `AGENTS.md`, `STATUS.md`, `docs/SETUP_AND_CONNECT.md` và toàn bộ unit test (`pytest` + `vitest`).**
5. **Chạy `scripts/check.ps1` xanh 100%** → đồng bộ `studio_seed/` lên R2 (`sync_brain_r2.py`) → deploy Cloudflare Worker → `git push` đồng bộ GitHub Workflows.
