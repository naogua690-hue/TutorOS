export async function downloadBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name.replace(/[<>:"/\\|?*\u0000-\u001f]/g, " ").trim() || "下载文件";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
