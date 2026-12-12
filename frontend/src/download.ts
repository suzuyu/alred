type Request = (path: string, body?: object) => Promise<any>;
export async function downloadFile(request: Request, path: string) {
  const base = path.split("?")[0];
  const info = await request(`${base}?info=true`);
  if (
    info.size_warning &&
    !window.confirm(
      `大容量ファイルです（${(info.size / 1024 ** 3).toFixed(2)} GiB）。ダウンロードを開始しますか？`,
    )
  )
    return;
  const link = document.createElement("a");
  link.href = `/api/v1/${base}?stream=true`;
  link.download = info.filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
}
