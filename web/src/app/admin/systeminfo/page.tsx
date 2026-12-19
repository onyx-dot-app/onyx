import { getBackendVersion } from "@/lib/app/svcSS";
import { getWebVersion } from "@/lib/app/utils";
import SystemInfoPage from "@/views/admin/SystemInfoPage";

export default async function Page() {
  let webVersion: string | null = null;
  let backendVersion: string | null = null;
  try {
    [webVersion, backendVersion] = await Promise.all([
      getWebVersion(),
      getBackendVersion(),
    ]);
  } catch (e) {
    console.log(`Version info fetch failed for system info page - ${e}`);
  }

  return (
    <SystemInfoPage webVersion={webVersion} backendVersion={backendVersion} />
  );
}
