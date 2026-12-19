# Model Request Image Optimization

When enabled, Open WebUI downscales and optionally converts inline images before sending a request to a model provider. The stored chat history, uploaded files, and UI previews keep their original images.

This is useful for slow connections when an agent repeatedly sends image-heavy history, such as Canva design renders, on every model call.

## Enable

Open **Admin Settings → Images → Images Sent to Models** and turn on **Optimize Images Sent to Models**.

| Setting                | Default | Range / values  | Description                                                                                                      |
| ---------------------- | ------- | --------------- | ---------------------------------------------------------------------------------------------------------------- |
| Maximum Dimension (px) | 1568    | 256–4096        | Images with a longer side are scaled down proportionally. Images are never enlarged.                             |
| Format                 | JPEG    | JPEG, WebP, PNG | JPEG has the widest provider compatibility. WebP is usually smaller. PNG only downscales and keeps transparency. |
| Quality                | 85      | 40–95           | Encoding quality for JPEG and WebP.                                                                              |

The same values can be seeded with environment variables:

- `MODEL_IMAGE_OPTIMIZE_ENABLED` (default `false`)
- `MODEL_IMAGE_OPTIMIZE_MAX_SIDE` (default `1568`)
- `MODEL_IMAGE_OPTIMIZE_FORMAT` (default `jpeg`)
- `MODEL_IMAGE_OPTIMIZE_QUALITY` (default `85`)

The admin settings are stored under the `model_images.optimize.*` config keys.

## Behavior

- Only inline `data:image/...;base64,...` images are processed. HTTP URLs and file links are left unchanged.
- EXIF orientation is applied and metadata is removed.
- JPEG output flattens transparency onto a white background; WebP keeps alpha.
- An image is kept unchanged if the result would not be smaller and it does not exceed the maximum dimension.
- Animated GIFs, SVG, malformed images, and unsupported formats are left unchanged. Processing errors never fail the request.
- Stored source images remain untouched; only the outgoing request copy is rewritten.
- Optimized results are cached in process memory by content hash and settings (bounded to 64 MB) so repeated history images are not re-encoded on every turn.

## Covered request paths

- Chat completions through the shared dispatch path, including OpenAI-compatible Chat Completions and Responses API, Ollama, and converted Anthropic requests; pipe functions also receive the optimized payload.
- Native Anthropic Messages passthrough and token counting requests.
- Images sent to external agents by the agent runner.

Image generation and image editing requests are not modified.
