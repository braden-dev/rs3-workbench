const MAX_BYTES = 2 * 1024 * 1024;
const MAX_EDGE = 1920;
const TYPES = ["image/jpeg", "image/png", "image/webp"];

export function isScreenshot(url: string, mime: string) {
  return typeof url === "string" && TYPES.includes(mime) && url.startsWith(`data:${mime};base64,`) &&
    url.length <= 4 * Math.ceil(MAX_BYTES / 3) + 32;
}

function compress(image: HTMLImageElement | HTMLCanvasElement) {
  const width = image instanceof HTMLImageElement ? image.naturalWidth : image.width;
  const height = image instanceof HTMLImageElement ? image.naturalHeight : image.height;
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context || !width || !height) throw new Error("No picture");
  let scale = Math.min(1, MAX_EDGE / Math.max(width, height));
  for (const quality of [0.88, 0.79, 0.7]) {
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    context.fillStyle = "#0b0f13";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL("image/jpeg", quality);
    if (isScreenshot(url, "image/jpeg") && url.length <= 4 * MAX_BYTES / 3) return url;
    scale *= 0.8;
  }
  throw new Error("Screenshot is too large");
}

/** Local only. Never request a device or screen-sharing permission. */
export async function captureView(): Promise<string | null> {
  const root = document.getElementById("root");
  if (!root) return null;
  const width = window.innerWidth;
  const height = window.innerHeight;
  const top = window.scrollY;
  try {
    const { toCanvas } = await import("html-to-image");
    const canvas = await toCanvas(root, {
      width, height,
      pixelRatio: Math.min(1, MAX_EDGE / Math.max(width, height)),
      style: { transform: `translateY(-${top}px)`, height: `${root.scrollHeight}px` },
      skipFonts: true,
      filter: (node) => {
        if (!(node instanceof Element)) return true;
        // Avoid cross-origin fetches and omit private form contents and other reports.
        return !node.matches("img, image, iframe, video, textarea, input:not([type=checkbox],[type=radio]), [hidden], [data-private]");
      },
    });
    return compress(canvas);
  } catch {
    // Some WebViews won't draw foreignObject or allow reading the resulting canvas.
    return null;
  }
}

export async function readScreenshot(file: File) {
  if (!TYPES.includes(file.type) || file.size > 16 * 1024 * 1024) throw new Error("Invalid image");
  const image = new Image();
  // data: is allowed on both desktop and web. No blob: URL or external request.
  image.src = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
  await image.decode();
  return compress(image);
}
