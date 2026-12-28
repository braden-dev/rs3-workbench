import { ConnectionSettings } from "../../desktop/ConnectionSettings";
import { useSession } from "../../state/session";
import { AccountSettings } from "./AccountSettings";
import { ProviderSettings } from "./ProviderSettings";
import { TravelUnlocks } from "./TravelUnlocks";
import { WikiSettings } from "./WikiSettings";

export function SettingsTab() {
  const { is_admin } = useSession();
  return (
    <>
      <ConnectionSettings />
      <AccountSettings />
      <TravelUnlocks />
      {is_admin && <ProviderSettings />}
      <WikiSettings />
    </>
  );
}
