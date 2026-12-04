window.addEventListener("DOMContentLoaded", async () => {
  const status = document.querySelector("#status");
  const details = document.querySelector("#details");
  try {
    const result = await window.__TAURI__.core.invoke("probe_status");
    if (!result.frozen || !result.native_retrieval || !result.native_delete) throw new Error("Bundled checks failed");
    status.textContent = "Bundled service and native retrieval passed.";
    details.textContent = `Python ${result.python_version} · SQLite ${result.sqlite_version}\nPrivate packaged interpreter · embedded offline assets\nNative module loaded · synthetic record stored, found and deleted`;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    await window.__TAURI__.core.invoke("finish_probe", {rendered: status.textContent.includes("passed")});
  } catch (error) {
    status.textContent = "Packaging check failed.";
    details.textContent = String(error);
  }
});
