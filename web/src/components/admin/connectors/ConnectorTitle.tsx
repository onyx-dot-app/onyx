import { NavLink } from "@opal/navigation";
import {
  type ConfluenceConfig,
  type Connector,
  type GithubConfig,
  type GitlabConfig,
  type JiraConfig,
  type JiraServiceManagementConfig,
  type SlackConfig,
  ValidSources,
  type ZulipConfig,
} from "@/lib/connectors/types";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { useTranslations } from "next-intl";

/** Narrow a connector instance to the configuration type of `source`. */
function isSourceConnector<T>(
  connector: Connector<unknown>,
  source: ValidSources
): connector is Connector<T> {
  return connector.source === source;
}

interface ConnectorTitleProps {
  connector: Connector<any>;
  ccPairId: number;
  ccPairName: string;
  isPublic?: boolean;
  owner?: string;
  isLink?: boolean;
  showMetadata?: boolean;
  className?: string;
}

export const ConnectorTitle = ({
  connector,
  ccPairId,
  ccPairName,
  owner,
  isPublic = true,
  isLink = true,
  showMetadata = true,
  className = "",
}: ConnectorTitleProps) => {
  const t = useTranslations("admin.connectorTitle.metadata");
  const sourceMetadata = getSourceMetadata(connector.source);

  let additionalMetadata = new Map<string, string>();
  if (connector.source === "github") {
    const typedConnector = connector as Connector<GithubConfig>;
    additionalMetadata.set(
      t("repo"),
      typedConnector.connector_specific_config.repositories
        ? `${typedConnector.connector_specific_config.repo_owner}/${
            typedConnector.connector_specific_config.repositories.includes(",")
              ? t("multipleRepos")
              : typedConnector.connector_specific_config.repositories
          }`
        : `${typedConnector.connector_specific_config.repo_owner}/*`
    );
  } else if (connector.source === "gitlab") {
    const typedConnector = connector as Connector<GitlabConfig>;
    additionalMetadata.set(
      t("repo"),
      `${typedConnector.connector_specific_config.project_owner}/${typedConnector.connector_specific_config.project_name}`
    );
  } else if (connector.source === "confluence") {
    const typedConnector = connector as Connector<ConfluenceConfig>;
    const wikiUrl = typedConnector.connector_specific_config.is_cloud
      ? `${typedConnector.connector_specific_config.wiki_base}/wiki/spaces/${typedConnector.connector_specific_config.space}`
      : `${typedConnector.connector_specific_config.wiki_base}/spaces/${typedConnector.connector_specific_config.space}`;
    additionalMetadata.set(t("wikiUrl"), wikiUrl);
    if (typedConnector.connector_specific_config.page_id) {
      additionalMetadata.set(
        t("pageId"),
        typedConnector.connector_specific_config.page_id
      );
    }
  } else if (isSourceConnector<JiraConfig>(connector, ValidSources.Jira)) {
    additionalMetadata.set(
      t("jiraProjectUrl"),
      connector.connector_specific_config.jira_project_url
    );
  } else if (
    isSourceConnector<JiraServiceManagementConfig>(
      connector,
      ValidSources.JiraServiceManagement
    )
  ) {
    additionalMetadata.set(
      t("jiraSiteUrl"),
      connector.connector_specific_config.jira_base_url
    );
  } else if (connector.source === "slack") {
    const typedConnector = connector as Connector<SlackConfig>;
    if (
      typedConnector.connector_specific_config?.channels &&
      typedConnector.connector_specific_config?.channels.length > 0
    ) {
      additionalMetadata.set(
        t("channels"),
        typedConnector.connector_specific_config.channels.join(", ")
      );
    }
    if (typedConnector.connector_specific_config.channel_regex_enabled) {
      additionalMetadata.set(t("channelRegexEnabled"), t("enabledTrue"));
    }
    if (
      typedConnector.connector_specific_config?.exclude_channels &&
      typedConnector.connector_specific_config.exclude_channels.length > 0
    ) {
      additionalMetadata.set(
        t("excludedChannels"),
        typedConnector.connector_specific_config.exclude_channels.join(", ")
      );
    }
    if (
      typedConnector.connector_specific_config.exclude_channel_regex_enabled
    ) {
      additionalMetadata.set(t("excludeChannelRegexEnabled"), t("enabledTrue"));
    }
    if (typedConnector.connector_specific_config.include_bot_messages) {
      additionalMetadata.set(t("includeBotMessages"), t("enabledTrue"));
    }
  } else if (connector.source === "zulip") {
    const typedConnector = connector as Connector<ZulipConfig>;
    additionalMetadata.set(
      t("realm"),
      typedConnector.connector_specific_config.realm_name
    );
  }

  const mainSectionClassName = `text-blue-500 dark:text-blue-100 flex w-fit ${className}`;
  const mainDisplay = (
    <>
      {sourceMetadata.icon({ size: 16 })}
      <div className="ms-1 my-auto text-xs font-medium truncate">
        {ccPairName || sourceMetadata.displayName}
      </div>
    </>
  );
  return (
    <div className="my-auto max-w-full">
      {isLink ? (
        <NavLink
          className={mainSectionClassName}
          href={`/admin/connector/${ccPairId}`}
        >
          {mainDisplay}
        </NavLink>
      ) : (
        <div className={mainSectionClassName}>{mainDisplay}</div>
      )}
      {showMetadata && additionalMetadata.size > 0 && (
        <div className="text-[10px] mt-0.5 text-gray-600 dark:text-gray-400">
          {Array.from(additionalMetadata.entries()).map(([key, value]) => {
            return (
              <div key={key} className="truncate">
                <i>{key}:</i> {value}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
