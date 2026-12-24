/** Match the backend's bounded PNG/JPEG/WebP uploads; never accept SVG or HTML. */
export function isInlineImage(value: string): boolean {
  if (value.length > 349550) return false
  const match = /^data:image\/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$/.exec(value)
  if (!match) return false
  try {
    const raw = atob(match[2])
    if (raw.length > 256 * 1024) return false
    if (match[1] === 'png') return raw.startsWith('\x89PNG\r\n\x1a\n')
    if (match[1] === 'jpeg') return raw.startsWith('\xff\xd8\xff')
    return raw.startsWith('RIFF') && raw.slice(8, 12) === 'WEBP'
  } catch { return false }
}
