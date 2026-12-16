// Keep the encoded cover within the API's 256 KiB decoded image limit.
export async function encodeCover(file: File) {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) throw new Error('Invalid image')
  const image = await createImageBitmap(file)
  try {
    const canvas = document.createElement('canvas')
    const context = canvas.getContext('2d')
    if (!context) throw new Error('Cannot resize image')
    for (const limit of [1280, 960, 720, 480]) {
      const scale = Math.min(1, limit / Math.max(image.width, image.height))
      canvas.width = Math.max(1, Math.round(image.width * scale))
      canvas.height = Math.max(1, Math.round(image.height * scale))
      context.drawImage(image, 0, 0, canvas.width, canvas.height)
      const url = canvas.toDataURL('image/webp', 0.82)
      if (url.startsWith('data:image/') && url.length <= 349520) return url
    }
    throw new Error('Image too large')
  } finally {
    image.close()
  }
}
