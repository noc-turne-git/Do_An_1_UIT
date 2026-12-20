// Detect the Markdown label/value convention without interpreting the values.
export function hasRichFactBlock(content: string) {
  return content.split(/\r?\n\s*\r?\n/).filter((paragraph) =>
    /^\p{Extended_Pictographic}\uFE0F?\s+\*\*[^*\r\n]+:\*\*\s+[^\r\n]+$/u.test(paragraph.trim())
  ).length >= 2
}
