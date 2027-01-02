package provider

import (
	"context"
	"fmt"
	"strconv"

	"github.com/hashicorp/terraform-plugin-framework-validators/stringvalidator"
	"github.com/hashicorp/terraform-plugin-framework/attr"
	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/path"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/booldefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/planmodifier"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringplanmodifier"
	"github.com/hashicorp/terraform-plugin-framework/schema/validator"
	"github.com/hashicorp/terraform-plugin-framework/tfsdk"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/onyx-dot-app/onyx/terraform-provider-onyx/internal/client"
)

var (
	_ resource.Resource                = (*agentResource)(nil)
	_ resource.ResourceWithConfigure   = (*agentResource)(nil)
	_ resource.ResourceWithImportState = (*agentResource)(nil)
	_ resource.ResourceWithModifyPlan  = (*agentResource)(nil)

	_ resource.ResourceWithValidateConfig = (*agentResource)(nil)
)

// NewAgentResource returns the onyx_agent resource.
func NewAgentResource() resource.Resource {
	return &agentResource{}
}

type agentResource struct {
	client *client.Client
}

type agentResourceModel struct {
	DocumentSetIDs              types.Set    `tfsdk:"document_set_ids"`
	ToolIDs                     types.Set    `tfsdk:"tool_ids"`
	StarterMessages             types.List   `tfsdk:"starter_messages"`
	LabelIDs                    types.Set    `tfsdk:"label_ids"`
	Users                       types.Set    `tfsdk:"users"`
	Groups                      types.Set    `tfsdk:"groups"`
	ID                          types.String `tfsdk:"id"`
	Name                        types.String `tfsdk:"name"`
	Description                 types.String `tfsdk:"description"`
	SystemPrompt                types.String `tfsdk:"system_prompt"`
	TaskPrompt                  types.String `tfsdk:"task_prompt"`
	IconName                    types.String `tfsdk:"icon_name"`
	DefaultModelConfigurationID types.String `tfsdk:"default_model_configuration_id"`
	SearchStartDate             types.String `tfsdk:"search_start_date"`
	DisplayPriority             types.Int64  `tfsdk:"display_priority"`
	ReplaceBaseSystemPrompt     types.Bool   `tfsdk:"replace_base_system_prompt"`
	DatetimeAware               types.Bool   `tfsdk:"datetime_aware"`
	IsPublic                    types.Bool   `tfsdk:"is_public"`
	IsListed                    types.Bool   `tfsdk:"is_listed"`
	InstallationPolicy          types.String `tfsdk:"installation_policy"`
	BuiltinAgent                types.Bool   `tfsdk:"builtin_agent"`
}

// starterMessageAttrTypes mirrors the nested block, for building list values.
var starterMessageAttrTypes = map[string]attr.Type{
	"name":    types.StringType,
	"message": types.StringType,
}

type starterMessageModel struct {
	Name    types.String `tfsdk:"name"`
	Message types.String `tfsdk:"message"`
}

func (r *agentResource) Metadata(_ context.Context, req resource.MetadataRequest, resp *resource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_agent"
}

func (r *agentResource) Schema(_ context.Context, _ resource.SchemaRequest, resp *resource.SchemaResponse) {
	resp.Schema = schema.Schema{
		MarkdownDescription: "An agent (assistant): a named set of instructions, knowledge and actions " +
			"that users can chat with.\n\n" +
			"Agent names are unique. Creating one under a name another agent already holds fails; " +
			"creating one under the name of a *deleted* agent revives that agent instead, keeping its " +
			"original id.\n\n" +
			"~> **Deleting an agent leaves a tombstone.** Onyx marks it deleted rather than removing " +
			"the row, so the name stays taken. Creating an agent under that name later revives the " +
			"tombstone, which is why a destroy followed by an apply returns the same agent id.",
		Attributes: map[string]schema.Attribute{
			"id": schema.StringAttribute{
				Computed:            true,
				MarkdownDescription: "Numeric agent id.",
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
			},
			"name": schema.StringAttribute{
				Required:            true,
				MarkdownDescription: "Agent name. Must be unique across the deployment.",
			},
			"description": schema.StringAttribute{
				Optional:            true,
				Computed:            true,
				Default:             stringdefault.StaticString(""),
				MarkdownDescription: "One line describing the agent, shown on its card.",
			},
			"system_prompt": schema.StringAttribute{
				Optional:            true,
				Computed:            true,
				Default:             stringdefault.StaticString(""),
				MarkdownDescription: "The agent's instructions, added to the system prompt.",
			},
			"task_prompt": schema.StringAttribute{
				Optional:            true,
				Computed:            true,
				Default:             stringdefault.StaticString(""),
				MarkdownDescription: "Extra instructions appended to each user message.",
			},
			"replace_base_system_prompt": schema.BoolAttribute{
				Optional: true,
				Computed: true,
				Default:  booldefault.StaticBool(false),
				MarkdownDescription: "Use `system_prompt` on its own instead of adding it to Onyx's " +
					"base prompt. Replacing the base prompt drops the instructions that make " +
					"citations and search work, so leave it off unless the agent needs full control.",
			},
			"datetime_aware": schema.BoolAttribute{
				Optional:            true,
				Computed:            true,
				Default:             booldefault.StaticBool(false),
				MarkdownDescription: "Tell the agent the current date and time.",
			},
			"document_set_ids": schema.SetAttribute{
				Optional:            true,
				ElementType:         types.StringType,
				MarkdownDescription: "Ids of the document sets the agent can search, e.g. `[onyx_document_set.handbook.id]`.",
			},
			"tool_ids": schema.SetAttribute{
				Optional:    true,
				ElementType: types.StringType,
				MarkdownDescription: "Ids of the actions the agent can call, e.g. `[onyx_custom_tool.weather.id]`. " +
					"Onyx keeps two built-in actions out of its own API responses, so attaching one of " +
					"those produces a permanent difference; attach custom actions and the ordinary " +
					"built-ins instead.",
			},
			"is_public": schema.BoolAttribute{
				Optional: true,
				Computed: true,
				MarkdownDescription: "Whether every user can use the agent. When `false`, only `users` and `groups` can. " +
					"Defaults to `true`, or to `false` when `is_listed = false`.",
			},
			"is_listed": schema.BoolAttribute{
				Optional: true,
				Computed: true,
				DeprecationMessage: "Onyx removed agent unlisting. Replace `is_listed = false` with " +
					"`is_public = false`, and remove `is_listed = true`.",
				MarkdownDescription: "Onyx removed agent unlisting. `is_listed = false` now means " +
					"`is_public = false`: Terraform writes the agent as private in the same call. It cannot be used " +
					"with `is_public = true`, `users` or `groups`. `true` or unset has no effect. Terraform keeps " +
					"the configured value and does not read it from Onyx. Replace `is_listed = false` with " +
					"`is_public = false`.",
			},
			"installation_policy": schema.StringAttribute{
				Optional: true,
				Computed: true,
				PlanModifiers: []planmodifier.String{
					stringplanmodifier.UseStateForUnknown(),
				},
				Validators: []validator.String{
					stringvalidator.OneOf("REQUIRED", "DEFAULT", "AVAILABLE"),
				},
				MarkdownDescription: "How users with access get a public agent: `REQUIRED` (on for " +
					"everyone, users cannot turn it off), `DEFAULT` (on until a user turns it off) " +
					"or `AVAILABLE` (a user adds it, the Onyx default). Onyx sets this through its " +
					"own endpoint, which needs organization-wide agent-management permission, so " +
					"Terraform applies it as a second call after the agent is written. Left out, " +
					"Terraform does not change it. Onyx versions before agent availability do not " +
					"return it, so it reads as null there.",
			},
			"display_priority": schema.Int64Attribute{
				Optional: true,
				Computed: true,
				MarkdownDescription: "Sort position in the assistant list. Lower sorts first. " +
					"Onyx reads this from the agent only when it is created, so a later change is " +
					"applied through its own endpoint as a second call. Removing the attribute " +
					"leaves the last value in place rather than clearing it. The second call needs " +
					"full admin access, so an API key with scoped permissions cannot change it.",
			},
			"icon_name": schema.StringAttribute{
				Optional:            true,
				MarkdownDescription: "Name of the built-in icon shown on the agent's card.",
			},
			"label_ids": schema.SetAttribute{
				Optional:            true,
				ElementType:         types.Int64Type,
				MarkdownDescription: "Ids of the labels the agent is filed under. Manage labels with `onyx_agent_label`.",
			},
			"default_model_configuration_id": schema.StringAttribute{
				Optional: true,
				MarkdownDescription: "Id of the model configuration the agent uses. Leave unset to use the " +
					"deployment default.",
			},
			"search_start_date": schema.StringAttribute{
				Optional: true,
				MarkdownDescription: "Ignore documents older than this date, as `YYYY-MM-DD` or a full " +
					"timestamp.\n\n" +
					"~> Onyx returns this field as a full timestamp, so Terraform keeps the configured " +
					"value and does not detect a change made outside it. The configured value is " +
					"re-sent on every apply.",
			},
			"users": schema.SetAttribute{
				Optional:    true,
				ElementType: types.StringType,
				MarkdownDescription: "User ids (UUIDs) that may use the agent when it is not public. " +
					"Enterprise Edition only.",
			},
			"groups": schema.SetAttribute{
				Optional:    true,
				ElementType: types.Int64Type,
				MarkdownDescription: "User group ids that may use the agent when it is not public. " +
					"Enterprise Edition only.",
			},
			"builtin_agent": schema.BoolAttribute{
				Computed: true,
				MarkdownDescription: "Whether Onyx ships the agent as a built-in. Built-in agents are " +
					"configured in the deployment, not through the API.",
			},
			"starter_messages": schema.ListNestedAttribute{
				Optional:            true,
				MarkdownDescription: "Suggested opening prompts, shown in the order given.",
				NestedObject: schema.NestedAttributeObject{
					Attributes: map[string]schema.Attribute{
						"name": schema.StringAttribute{
							Required:            true,
							MarkdownDescription: "Short label shown on the button.",
						},
						"message": schema.StringAttribute{
							Required:            true,
							MarkdownDescription: "Message sent when the user picks it.",
						},
					},
				},
			},
		},
	}
}

// ValidateConfig rejects is_listed = false where it would conflict with the
// access that the configuration also asks for.
func (r *agentResource) ValidateConfig(ctx context.Context, req resource.ValidateConfigRequest, resp *resource.ValidateConfigResponse) {
	var isListed, isPublic types.Bool
	var users, groups types.Set
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("is_listed"), &isListed)...)
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("is_public"), &isPublic)...)
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("users"), &users)...)
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("groups"), &groups)...)
	if resp.Diagnostics.HasError() || !isKnownFalse(isListed) {
		return
	}
	if isPublic.Equal(types.BoolValue(true)) {
		resp.Diagnostics.AddAttributeError(path.Root("is_listed"),
			"is_listed = false conflicts with is_public = true",
			"`is_listed = false` means `is_public = false`, so it cannot be used with `is_public = true`. "+
				"Set `is_public = false` and remove `is_listed`, or remove both to make the agent public.")
	}
	if hasElements(users) || hasElements(groups) {
		resp.Diagnostics.AddAttributeError(path.Root("is_listed"),
			"is_listed = false conflicts with users and groups",
			"Onyx removed the user and group shares of each unlisted agent, because an unlisted agent "+
				"was hidden from those people. Writing the shares again would show the agent to them. "+
				"Remove `is_listed` or remove `users` and `groups`. To share the agent with these users "+
				"and groups, replace `is_listed = false` with `is_public = false`.")
	}
}

// ModifyPlan sets the default of is_public here and not as a schema default:
// a schema default fills an unset is_public before this point, and is_listed =
// false needs to know that is_public was unset.
func (r *agentResource) ModifyPlan(ctx context.Context, req resource.ModifyPlanRequest, resp *resource.ModifyPlanResponse) {
	if req.Plan.Raw.IsNull() {
		return
	}
	var configListed, configPublic types.Bool
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("is_listed"), &configListed)...)
	resp.Diagnostics.Append(req.Config.GetAttribute(ctx, path.Root("is_public"), &configPublic)...)
	stateListed, statePublic := types.BoolNull(), types.BoolNull()
	if !req.State.Raw.IsNull() {
		resp.Diagnostics.Append(req.State.GetAttribute(ctx, path.Root("is_listed"), &stateListed)...)
		resp.Diagnostics.Append(req.State.GetAttribute(ctx, path.Root("is_public"), &statePublic)...)
	}
	if resp.Diagnostics.HasError() {
		return
	}

	plannedPublic := configPublic
	if configPublic.IsNull() {
		if configListed.IsUnknown() {
			plannedPublic = types.BoolUnknown()
		} else {
			plannedPublic = types.BoolValue(!isKnownFalse(configListed))
		}
	}
	resp.Diagnostics.Append(resp.Plan.SetAttribute(ctx, path.Root("is_public"), plannedPublic)...)

	// Provider 0.3 stored is_listed = true for an unset attribute. Keep that
	// value, so that the upgrade plans no change.
	plannedListed := configListed
	if configListed.IsNull() && stateListed.Equal(types.BoolValue(true)) {
		plannedListed = stateListed
	}
	resp.Diagnostics.Append(resp.Plan.SetAttribute(ctx, path.Root("is_listed"), plannedListed)...)

	if isKnownFalse(stateListed) && !configListed.IsUnknown() && !isKnownFalse(configListed) &&
		isKnownFalse(statePublic) && plannedPublic.Equal(types.BoolValue(true)) {
		resp.Diagnostics.AddAttributeWarning(path.Root("is_listed"),
			"The agent becomes public",
			"`is_listed = false` was removed from the configuration, so `is_public` falls back to its "+
				"default of `true` and every user can use the agent. To keep the agent private, set "+
				"`is_public = false`.")
	}
}

func isKnownFalse(value types.Bool) bool {
	return value.Equal(types.BoolValue(false))
}

func hasElements(value types.Set) bool {
	return !value.IsNull() && !value.IsUnknown() && len(value.Elements()) > 0
}

func (r *agentResource) Configure(_ context.Context, req resource.ConfigureRequest, resp *resource.ConfigureResponse) {
	r.client = clientFromResourceConfigure(req, resp)
}

// writeFromModel builds the body shared by create and update. Both replace the
// whole agent, so every managed field is always sent.
func (r *agentResource) writeFromModel(
	ctx context.Context,
	model agentResourceModel,
	diags *diag.Diagnostics,
) (client.AgentWrite, bool) {
	documentSetIDs, setDiags := stringSetToInt64s(ctx, model.DocumentSetIDs, "document_set_ids")
	diags.Append(setDiags...)

	toolIDs, toolDiags := stringSetToInt64s(ctx, model.ToolIDs, "tool_ids")
	diags.Append(toolDiags...)

	labelIDs, labelDiags := int64SetValues(ctx, model.LabelIDs)
	diags.Append(labelDiags...)

	users, userDiags := stringSetValues(ctx, model.Users)
	diags.Append(userDiags...)

	groups, groupDiags := int64SetValues(ctx, model.Groups)
	diags.Append(groupDiags...)

	starterMessages := []client.StarterMessage{}
	if !model.StarterMessages.IsNull() && !model.StarterMessages.IsUnknown() {
		var entries []starterMessageModel
		diags.Append(model.StarterMessages.ElementsAs(ctx, &entries, false)...)
		for _, entry := range entries {
			starterMessages = append(starterMessages, client.StarterMessage{
				Name:    entry.Name.ValueString(),
				Message: entry.Message.ValueString(),
			})
		}
	}

	var defaultModelConfigurationID *int64
	if !model.DefaultModelConfigurationID.IsNull() && !model.DefaultModelConfigurationID.IsUnknown() {
		parsed, ok := parseID(model.DefaultModelConfigurationID, "model configuration", diags)
		if !ok {
			return client.AgentWrite{}, false
		}
		defaultModelConfigurationID = &parsed
	}

	if diags.HasError() {
		return client.AgentWrite{}, false
	}

	isPublic := model.IsPublic.ValueBool()
	return client.AgentWrite{
		Name:                        model.Name.ValueString(),
		Description:                 model.Description.ValueString(),
		DocumentSetIDs:              documentSetIDs,
		ToolIDs:                     toolIDs,
		SystemPrompt:                model.SystemPrompt.ValueString(),
		TaskPrompt:                  model.TaskPrompt.ValueString(),
		DatetimeAware:               model.DatetimeAware.ValueBool(),
		ReplaceBaseSystemPrompt:     model.ReplaceBaseSystemPrompt.ValueBool(),
		IsPublic:                    &isPublic,
		IconName:                    stringPointer(model.IconName),
		DisplayPriority:             int64Pointer(model.DisplayPriority),
		StarterMessages:             starterMessages,
		LabelIDs:                    labelIDs,
		DefaultModelConfigurationID: defaultModelConfigurationID,
		SearchStartDate:             stringPointer(model.SearchStartDate),
		Users:                       users,
		Groups:                      groups,
	}, true
}

// applyRemoteAgent copies the server's view into the model.
//
// search_start_date is left alone. Onyx parses it into a timestamp and returns
// that, so reading it back would rewrite a plain date into a form the
// configuration never used and report a change on every plan.
func applyRemoteAgent(ctx context.Context, model *agentResourceModel, remote *client.Agent, diags *diag.Diagnostics) bool {
	documentSetIDs := idSetFromInt64s(ctx, model.DocumentSetIDs, remote.DocumentSetIDs(), diags)
	toolIDs := idSetFromInt64s(ctx, model.ToolIDs, remote.ToolIDs(), diags)

	labelIDs := model.LabelIDs
	if len(remote.LabelIDs()) > 0 || !model.LabelIDs.IsNull() {
		value, labelDiags := types.SetValueFrom(ctx, types.Int64Type, remote.LabelIDs())
		diags.Append(labelDiags...)
		labelIDs = value
	}

	users := model.Users
	if len(remote.UserIDs()) > 0 || !model.Users.IsNull() {
		value, userDiags := types.SetValueFrom(ctx, types.StringType, remote.UserIDs())
		diags.Append(userDiags...)
		users = value
	}

	groups := model.Groups
	if len(remote.Groups) > 0 || !model.Groups.IsNull() {
		value, groupDiags := types.SetValueFrom(ctx, types.Int64Type, remote.Groups)
		diags.Append(groupDiags...)
		groups = value
	}

	starterMessages := model.StarterMessages
	if len(remote.StarterMessages) > 0 || !model.StarterMessages.IsNull() {
		entries := make([]starterMessageModel, 0, len(remote.StarterMessages))
		for _, message := range remote.StarterMessages {
			entries = append(entries, starterMessageModel{
				Name:    types.StringValue(message.Name),
				Message: types.StringValue(message.Message),
			})
		}
		value, messageDiags := types.ListValueFrom(ctx, types.ObjectType{AttrTypes: starterMessageAttrTypes}, entries)
		diags.Append(messageDiags...)
		starterMessages = value
	}

	if diags.HasError() {
		return false
	}

	model.ID = types.StringValue(strconv.FormatInt(remote.ID, 10))
	model.Name = types.StringValue(remote.Name)
	model.Description = types.StringValue(remote.Description)
	// The prompts are required on write but nullable on read, so an unset one
	// round-trips as the empty string rather than flipping to null.
	model.SystemPrompt = types.StringValue(stringOrEmpty(remote.SystemPrompt))
	model.TaskPrompt = types.StringValue(stringOrEmpty(remote.TaskPrompt))
	model.ReplaceBaseSystemPrompt = types.BoolValue(remote.ReplaceBaseSystemPrompt)
	model.DatetimeAware = types.BoolValue(remote.DatetimeAware)
	model.DocumentSetIDs = documentSetIDs
	model.ToolIDs = toolIDs
	model.IsPublic = types.BoolValue(remote.IsPublic)
	if remote.InstallationPolicy == "" {
		model.InstallationPolicy = types.StringNull()
	} else {
		model.InstallationPolicy = types.StringValue(remote.InstallationPolicy)
	}
	model.BuiltinAgent = types.BoolValue(remote.BuiltinAgent)
	model.StarterMessages = starterMessages
	model.LabelIDs = labelIDs
	model.Users = users
	model.Groups = groups
	if remote.IconName == nil {
		model.IconName = types.StringNull()
	} else {
		model.IconName = types.StringValue(*remote.IconName)
	}
	if remote.DisplayPriority == nil {
		model.DisplayPriority = types.Int64Null()
	} else {
		model.DisplayPriority = types.Int64Value(*remote.DisplayPriority)
	}
	if remote.DefaultModelConfigurationID == nil {
		model.DefaultModelConfigurationID = types.StringNull()
	} else {
		model.DefaultModelConfigurationID = types.StringValue(
			strconv.FormatInt(*remote.DefaultModelConfigurationID, 10))
	}
	return true
}

// idSetFromInt64s renders ids as a set of strings, keeping an unset attribute
// null when the server reports nothing so an empty result is not a change.
func idSetFromInt64s(ctx context.Context, current types.Set, ids []int64, diags *diag.Diagnostics) types.Set {
	if len(ids) == 0 && current.IsNull() {
		return current
	}
	values := make([]string, 0, len(ids))
	for _, id := range ids {
		values = append(values, strconv.FormatInt(id, 10))
	}
	value, setDiags := types.SetValueFrom(ctx, types.StringType, values)
	diags.Append(setDiags...)
	return value
}

// stringOrEmpty reads a nullable string, mapping null to the empty string.
func stringOrEmpty(value *string) string {
	if value == nil {
		return ""
	}
	return *value
}

// applyInstallationPolicy applies installation_policy through its own
// endpoint, which needs organization-wide agent management. It reads the
// configuration, not the plan: the plan holds the computed state value when
// the attribute is left out, and an owner without that right must still be
// able to update the agent. It also needs the plan to agree: with
// lifecycle.ignore_changes the plan keeps the stored value, and writing the
// configured one would change the agent behind that setting.
func (r *agentResource) applyInstallationPolicy(ctx context.Context, id int64, config tfsdk.Config, planned types.String, remote *client.Agent) error {
	var configured types.String
	if diags := config.GetAttribute(ctx, path.Root("installation_policy"), &configured); diags.HasError() {
		return fmt.Errorf("read installation_policy from the configuration")
	}
	if configured.IsNull() || configured.IsUnknown() || !planned.Equal(configured) ||
		remote.InstallationPolicy == configured.ValueString() {
		return nil
	}
	if err := r.client.SetAgentInstallationPolicy(ctx, id, configured.ValueString()); err != nil {
		return err
	}
	remote.InstallationPolicy = configured.ValueString()
	return nil
}

// applyDisplayPriority applies display_priority, which the upsert ignores once
// the agent exists, and reports the value that ended up stored.
//
// The endpoint can only set a number, so an attribute cleared in the
// configuration is left as it is. Marking it computed makes that the declared
// behaviour rather than a difference that never settles.
func (r *agentResource) applyDisplayPriority(ctx context.Context, id int64, desired types.Int64, remote *client.Agent) error {
	if desired.IsNull() || desired.IsUnknown() {
		return nil
	}
	if remote.DisplayPriority != nil && *remote.DisplayPriority == desired.ValueInt64() {
		return nil
	}
	if err := r.client.SetAgentDisplayPriority(ctx, id, desired.ValueInt64()); err != nil {
		return err
	}
	priority := desired.ValueInt64()
	remote.DisplayPriority = &priority
	return nil
}

func (r *agentResource) Create(ctx context.Context, req resource.CreateRequest, resp *resource.CreateResponse) {
	var plan agentResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}

	write, ok := r.writeFromModel(ctx, plan, &resp.Diagnostics)
	if !ok {
		return
	}

	remote, err := r.client.CreateAgent(ctx, write)
	if err != nil {
		resp.Diagnostics.AddError("Failed to create Onyx agent", err.Error())
		return
	}

	// installation_policy is a follow-up call. A failure is reported after the
	// state is written, so the agent that now exists stays tracked.
	followUpErr := r.applyInstallationPolicy(ctx, remote.ID, req.Config, plan.InstallationPolicy, remote)

	if !applyRemoteAgent(ctx, &plan, remote, &resp.Diagnostics) {
		// Record the id even so. Names are unique, so an agent left out of
		// state would fail every later apply as a duplicate.
		plan.ID = types.StringValue(strconv.FormatInt(remote.ID, 10))
		resp.Diagnostics.Append(resp.State.Set(ctx, plan)...)
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, plan)...)
	if followUpErr != nil {
		resp.Diagnostics.AddError("Failed to finish creating the Onyx agent", followUpErr.Error())
	}
}

func (r *agentResource) Read(ctx context.Context, req resource.ReadRequest, resp *resource.ReadResponse) {
	var state agentResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	id, ok := parseID(state.ID, "agent", &resp.Diagnostics)
	if !ok {
		return
	}

	remote, found, err := r.client.LookupAgent(ctx, id)
	if err != nil {
		resp.Diagnostics.AddError("Failed to read Onyx agent", err.Error())
		return
	}
	if !found {
		resp.State.RemoveResource(ctx)
		return
	}
	if !applyRemoteAgent(ctx, &state, remote, &resp.Diagnostics) {
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, state)...)
}

func (r *agentResource) Update(ctx context.Context, req resource.UpdateRequest, resp *resource.UpdateResponse) {
	var plan, state agentResourceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	id, ok := parseID(state.ID, "agent", &resp.Diagnostics)
	if !ok {
		return
	}
	write, ok := r.writeFromModel(ctx, plan, &resp.Diagnostics)
	if !ok {
		return
	}

	remote, err := r.client.UpdateAgent(ctx, id, write)
	if err != nil {
		resp.Diagnostics.AddError("Failed to update Onyx agent", err.Error())
		return
	}

	// The agent itself is already written, so a failure here is reported after
	// the state is saved rather than leaving state describing the old agent.
	followUpErr := r.applyDisplayPriority(ctx, id, plan.DisplayPriority, remote)
	if followUpErr == nil {
		followUpErr = r.applyInstallationPolicy(ctx, id, req.Config, plan.InstallationPolicy, remote)
	}

	if !applyRemoteAgent(ctx, &plan, remote, &resp.Diagnostics) {
		return
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, plan)...)
	if followUpErr != nil {
		resp.Diagnostics.AddError("Failed to finish updating the Onyx agent", followUpErr.Error())
	}
}

func (r *agentResource) Delete(ctx context.Context, req resource.DeleteRequest, resp *resource.DeleteResponse) {
	var state agentResourceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}

	id, ok := parseID(state.ID, "agent", &resp.Diagnostics)
	if !ok {
		return
	}

	err := r.client.DeleteAgent(ctx, id)
	if err == nil || client.IsNotFound(err) {
		return
	}
	// An agent that is already a tombstone fails this call, and not with a 404:
	// the lookup behind it rejects a deleted agent, and the handler reports that
	// as a permission error. Confirm it is really gone before failing a destroy.
	if _, found, lookupErr := r.client.LookupAgent(ctx, id); lookupErr == nil && !found {
		return
	}
	resp.Diagnostics.AddError("Failed to delete Onyx agent", err.Error())
}

func (r *agentResource) ImportState(ctx context.Context, req resource.ImportStateRequest, resp *resource.ImportStateResponse) {
	resource.ImportStatePassthroughID(ctx, path.Root("id"), req, resp)
}
