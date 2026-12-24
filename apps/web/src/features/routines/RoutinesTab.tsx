import { ConnectionSettings } from "../../desktop/ConnectionSettings";
import { AccountSettings } from "../settings/AccountSettings";
import { ProviderSettings } from "../settings/ProviderSettings";
import { WikiSettings } from "../settings/WikiSettings";
import { useSession } from "../../state/session";
import { Routines } from "./Routines";

export function RoutinesTab() {
  const { is_admin } = useSession();
  return (
    <>
      <Routines />
      <ConnectionSettings />
      <AccountSettings />
      {is_admin && <ProviderSettings />}
      <WikiSettings />
    </>
  );
}
