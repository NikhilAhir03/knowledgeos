export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10240 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Where in a document a passage sits: "page 3", a heading path, or both. */
export function locationLabel(source: { page: number | null; heading: string | null }): string {
  // The API joins nested headings with " > "; a proper angle quote reads better.
  const heading = source.heading?.replaceAll(" > ", " \u203a ") ?? null;
  return [source.page !== null ? `page ${source.page}` : null, heading].filter(Boolean).join(", ");
}
