// Development-only visual fixture (`npm run dev`, then ?fixture=1). Production
// builds replace import.meta.env.DEV with false, so the fixture is never bundled.
const fixture = import.meta.env.DEV && typeof window !== 'undefined' && new URLSearchParams(window.location.search).has('fixture');
export const native = '__TAURI_INTERNALS__' in window || fixture;
export async function request<T>(operation: string, payload: unknown = {}): Promise<T> {
  if (fixture) return (await import('./dev_fixture')).handle(operation, payload) as Promise<T>;
  if (!('__TAURI_INTERNALS__' in window)) throw new Error('Open the desktop application to connect to your private local service.');
  const {invoke} = await import('@tauri-apps/api/core');
  return invoke<T>('product_request', {operation, payload});
}
export async function finishSmoke(report: unknown) {
  const {invoke} = await import('@tauri-apps/api/core');
  return invoke('finish_smoke', {report});
}
