import { Text } from "@opal/components";
import { markdown } from "@opal/utils";
import { useTranslations } from "next-intl";

export function useGoogleWorkspaceNotice() {
  const t = useTranslations("plugins.member.connection");
  return markdown(
    t("googleWorkspacePrivacy", {
      url: "https://onyx.app/legal/privacy-policy",
    })
  );
}

export default function GoogleWorkspaceNotice() {
  const notice = useGoogleWorkspaceNotice();
  return (
    <Text as="p" font="secondary-body" color="text-03">
      {notice}
    </Text>
  );
}
