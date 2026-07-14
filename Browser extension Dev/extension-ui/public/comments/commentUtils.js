// ----------------------------------------------------
// Normalize comments
// ----------------------------------------------------
function stripAuthorPrefix(text = "", author = null) {
  let cleaned = String(text || "").replace(/\s+/g, " ").trim()
  const authorText = String(author || "").replace(/\s+/g, " ").trim()

  if (!cleaned || !authorText) {
    return cleaned
  }

  const escapeRegExp = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  const authorVariants = [authorText, authorText.replace(/^@+/, "")]

  authorVariants.forEach((variant) => {
    if (!variant) return
    const pattern = new RegExp(
      `^\\s*@?${escapeRegExp(variant)}\\s*(?:[:：,\\-|"'“”‘’]+|\\bsaid\\b\\s*[:：-]?)?\\s*`,
      "i"
    )
    cleaned = cleaned.replace(pattern, "").trim()
  })

  if (cleaned.length >= 2 && cleaned[0] === cleaned[cleaned.length - 1] && ['"', "'"].includes(cleaned[0])) {
    cleaned = cleaned.slice(1, -1).trim()
  }

  return cleaned
}

// Trailing "See more" / "Read more" / "Show more" labels strongly suggest the
// platform truncated a long comment in the visible DOM and only loads the rest
// after a click. We strip the suffix here for display and surface the signal
// via metadata.truncated_by_platform so the UI can show a hint.
const TRAILING_EXPANDER_RE =
  /(?:\s+|[\s"'“”‘’([{]+)(?:read more|show more|see more|show less)(?:[\s"'“”‘’)\]}.,!?]*)$/i

function detectAndStripTrailingUiCta(text = "") {
  let cleaned = String(text || "").replace(/\s+/g, " ").trim()
  let hadExpander = false

  if (!cleaned) {
    return { text: cleaned, hadExpander }
  }

  const match = cleaned.match(TRAILING_EXPANDER_RE)
  if (match && match.index !== undefined) {
    hadExpander = true
    cleaned = cleaned.slice(0, match.index).trim()
  }

  if (cleaned.length >= 2 && cleaned[0] === cleaned[cleaned.length - 1] && ['"', "'"].includes(cleaned[0])) {
    cleaned = cleaned.slice(1, -1).trim()
  }

  return { text: cleaned, hadExpander }
}

export const normalizeComments = (comments) => {
  return (comments || []).map((c) => {
    if (typeof c === "string") {
      const stripped = detectAndStripTrailingUiCta(c)
      return {
        text: stripped.text,
        likes: 0,
        timestamp: null,
        author: null,
        is_reply: false,
        reply_depth: 0,
        parent_comment_id: null,
        source_comment_id: null,
        metadata: { truncated_by_platform: stripped.hadExpander }
      };
    }

    const stripped = detectAndStripTrailingUiCta(stripAuthorPrefix(c?.text || "", c?.author || null))
    const backendMetadata = c?.metadata || {}
    const backendTruncated = Boolean(backendMetadata.truncated_by_platform)

    return {
      ...c,
      text: stripped.text,
      likes: c?.likes || 0,
      timestamp: c?.timestamp || null,
      author: c?.author || null,
      is_reply: Boolean(c?.is_reply),
      reply_depth: Number.isFinite(c?.reply_depth) ? c.reply_depth : 0,
      parent_comment_id: c?.parent_comment_id || null,
      source_comment_id: c?.source_comment_id || null,
      metadata: {
        ...backendMetadata,
        truncated_by_platform: backendTruncated || stripped.hadExpander
      }
    };
  });
};
