// stumpdown.org/plan/<token>: log the open with the Apps Script tracker, then send the reader to the plan Doc.
const TRACKER = "https://script.google.com/macros/s/AKfycbzlqrcuEgj75raJJpPPs9btCxxGRDlHAqbbMwS1k2B_0tcA-Dw6qgUHl-J3VZTqJt9LsA/exec";
const DOC = "https://docs.google.com/document/d/1pJyaNg0qOUgvdWZ2TTbjPVb4r4pOq4oMPtRc74uwqpc/edit";

export async function onRequest({ params, waitUntil }) {
  const token = String(params.token || "").replace(/[^a-zA-Z0-9]/g, "").slice(0, 40);
  if (token) waitUntil(fetch(`${TRACKER}?t=${token}`, { redirect: "follow" }).catch(() => {}));
  return new Response(null, { status: 302, headers: { Location: DOC, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" } });
}
