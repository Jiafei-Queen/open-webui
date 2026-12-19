# Custom lightweight image with multimodal page retrieval

`Dockerfile.custom` builds a standard Open WebUI image without local model runtimes
(`torch`, `transformers`, `sentence-transformers`, Whisper, RapidOCR, OpenCV). It keeps
local document parsing, Chroma, and the standard web backend, and adds a
page-image pipeline for scanned PDFs.

## Build

Embedding, reranking, STT/TTS, and vision summarization must use external services
(OpenAI-compatible, Ollama, Azure OpenAI, etc.). Build the image on a PC or CI runner,
not on the Raspberry Pi:

```bash
docker buildx build --platform linux/arm64 \
  -f Dockerfile.custom \
  -t open-webui:custom .
```

The backend installs `backend/requirements-custom.lock`; no torch wheels or model
weights are downloaded during the build.

The **Custom Docker Image** GitHub Actions workflow can also build and push a
multi-architecture image to `ghcr.io/<owner>/<repo>:custom` when run manually. It builds
`linux/amd64` and `linux/arm64` on native `ubuntu-latest` and `ubuntu-24.04-arm` runners,
then merges the pushed digests into a single manifest.

## Required runtime configuration

Local embeddings are unavailable. Configure an external embedding engine before
uploading knowledge files, for example:

```bash
RAG_EMBEDDING_ENGINE=openai
RAG_EMBEDDING_MODEL=your-embedding-model
OPENAI_API_BASE_URL=https://your-embedding-service/v1
OPENAI_API_KEY=...
```

Or select an external embedding engine in **Admin Settings > Documents**.

## Scanned PDF flow

1. During ingestion, PDFs are parsed page by page. Pages with less text than
   `RAG_PAGE_IMAGES_MIN_TEXT_CHARS` are treated as scanned pages.
2. Scanned pages are rendered with `pypdfium2` and sent to a vision model. The returned
   Markdown summary/transcription is indexed for retrieval, along with the page number
   and a `page_image` marker.
3. When retrieved sources include a marked page, the original page image is rendered
   (or reused from cache) and attached to the last user message as an `image_url` block
   for a vision-capable chat model. Non-vision models keep using the stored summary text.
4. Injected images exist only in the outgoing model request; they are not written to
   chat history. The page count is capped by `RAG_PAGE_IMAGES_MAX_PER_QUERY`.

The vision model used for summaries is configured in
**Admin Settings > System Model > Documents > Page Image Summary Model**. If unset, the
System Model default/external model is used. The selected model must advertise vision
capability. It can also be set with `PAGE_IMAGE_MODEL` (or
`SYSTEM_MODEL_PAGE_IMAGE`).

## Page image settings

Set these as environment variables. The page-image keys except the timeout are also
exposed by the retrieval config API:

| Setting                           | Default   | Description                                                                        |
| --------------------------------- | --------- | ---------------------------------------------------------------------------------- |
| `RAG_PAGE_IMAGES_ENABLED`         | `true`    | Enable page summaries and query-time page images                                   |
| `RAG_PAGE_IMAGES_PAGES`           | `scanned` | `scanned` attaches only scanned pages; `all` attaches any retrieved PDF page image |
| `RAG_PAGE_IMAGES_MAX_PER_QUERY`   | `3`       | Maximum page images attached to one request                                        |
| `RAG_PAGE_IMAGES_MAX_WIDTH`       | `1280`    | Maximum rendered JPEG width in pixels                                              |
| `RAG_PAGE_IMAGES_QUALITY`         | `78`      | JPEG quality (1-95)                                                                |
| `RAG_PAGE_IMAGES_MIN_TEXT_CHARS`  | `20`      | Pages below this extracted text length are treated as scanned                      |
| `RAG_PAGE_IMAGES_SUMMARY_PROMPT`  | built-in  | Prompt used for scanned page summaries                                             |
| `RAG_PAGE_IMAGES_SUMMARY_TIMEOUT` | `180`     | Vision summary request timeout in seconds                                          |

Page images are cached under `DATA_DIR/page_images/<file_id>/`, and summaries are cached
alongside them keyed by file hash, page, model, prompt, and image settings. Re-indexing
reuses matching cache entries. Deleting a file or all files removes its cache directory.

Rendered pages are also available to authenticated users with read access:

```text
GET /api/v1/files/{file_id}/pages/{page}
```

`{page}` is 1-based.

## Limitations

- Local embedding/reranking models, local Whisper STT, and local TTS are unavailable.
- `PDF_EXTRACT_IMAGES=true` requires RapidOCR, which is not installed; the loader skips
  local image OCR instead of failing.
- `TEXT_SPLITTER=token_transformers` requires `transformers` and is unavailable.
- `RAG_PAGE_IMAGES_PAGES=scanned` requires a vision model for scanned pages. If a page
  has no text and summarization fails, ingestion fails with a clear error rather than
  silently dropping the page.
- The page image pipeline applies to PDFs parsed by the built-in local loader; external
  content extraction engines keep their own page model.
