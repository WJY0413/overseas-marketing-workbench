# HTTP 与存储兼容清单

从 7ee8335d441471082b84f20d5f0012a0086e53cf 的 app/main.py 静态提取 70 个 HTTP 方法和路径，以及 app/models.py 的 18 个 ORM 表。候选保留所有入口。路径核对只证明接口仍存在，行为证据见回归矩阵。

原有 ORM 表包括 `companies`, `contacts`, `contact_routes`, `draft_prep_items`, `email_templates`, `template_rotation_policies`, `sender_accounts`, `email_drafts`, `queue_handoff_runs`, `activity_records`, `bounce_records`, `follow_up_rules`, `suppressions`, `email_events`, `app_settings`, `source_identity_links`, `master_sync_runs`, `master_sync_conflicts`。另有统一库和外部库兼容读取，外部 schema 随用户指定的数据源变化。

新增表为 inbox_state、inbox_headers、address_cards 和 agent_drafts。前三者按收件或通讯录首次使用创建，最后一个按审批工作流创建。表与队列共用 workbench.db。账户配置与代理访问令牌不写入这些表。

app.entry 优先处理 /health、/static、/inbox、/inbox/file、/address-book、/agent/review 和 /api/agent。满足条件的首页使用只读快照。其他入口委派给原业务应用。

| 方法 | 路径 | v6.0.5 行 | RC 行 | 处理函数 |
|---|---|---:|---:|---|
|GET|`/`|1044|1091|`index`|
|GET|`/drafts/{draft_id}/preview`|1177|1211|`saved_draft_preview`|
|POST|`/drafts/audit-pending`|1188|1222|`audit_pending_drafts`|
|GET|`/signature/preview`|1194|1228|`signature_preview`|
|GET|`/senders`|1220|1254|`senders_page`|
|GET|`/send-records`|1235|1269|`send_records_page`|
|POST|`/bounces/scan`|1287|1321|`scan_bounces_now`|
|GET|`/bounces/log`|1303|1338|`download_bounce_log`|
|POST|`/settings/send-mode`|1311|1347|`update_send_mode`|
|GET|`/settings`|1325|1362|`settings_page`|
|POST|`/settings/linkedin-library`|1349|1386|`update_linkedin_library`|
|POST|`/settings/signature`|1377|1414|`update_signature_settings`|
|POST|`/settings/signature/import-docx`|1432|1469|`import_signature_docx`|
|GET|`/linkedin-connections`|1455|1492|`linkedin_connections_page`|
|GET|`/linkedin-library`|1467|1504|`linkedin_library_page`|
|POST|`/linkedin-connections/confirm`|1482|1519|`confirm_linkedin_connection_batch`|
|POST|`/linkedin-connections/{source_record_id}/restore`|1499|1536|`restore_linkedin_mistag`|
|GET|`/crm`|1515|1552|`crm_page`|
|POST|`/crm/companies`|1576|1613|`create_crm_company`|
|POST|`/crm/no-go/import`|1615|1652|`import_no_go_company_list`|
|POST|`/crm/no-go/feedback`|1644|1681|`send_no_go_feedback`|
|GET|`/rules`|1653|1690|`rules_page`|
|GET|`/compliance`|1673|1710|`compliance_page`|
|POST|`/import`|1689|1726|`import_file`|
|POST|`/api/imports/bd-database-json`|1706|1743|`import_bd_database_json`|
|POST|`/draft-prep/clear`|1731|1768|`clear_draft_prep`|
|POST|`/draft-prep/{contact_id}/remove`|1738|1775|`remove_draft_prep_contact`|
|POST|`/draft-prep/add-from-crm`|1745|1782|`add_draft_prep_from_crm`|
|POST|`/draft-prep/add`|1807|1844|`add_draft_prep_contact`|
|POST|`/draft-prep/{contact_id}/update`|1875|1912|`update_draft_prep_contact`|
|GET|`/templates/{template_id}/preview`|1955|1992|`template_preview`|
|GET|`/templates`|1967|2004|`templates_page`|
|GET|`/planner`|1989|2026|`planner_page`|
|POST|`/planner/policies/{template_id}`|2015|2052|`save_planner_policy`|
|POST|`/api/planner/run`|2039|2076|`run_integrated_planner`|
|POST|`/templates`|2054|2091|`create_template`|
|POST|`/templates/signature`|2090|2127|`save_signature_template`|
|POST|`/templates/signature/import-docx`|2105|2142|`import_signature_template_file`|
|POST|`/templates/{template_id}/settings`|2136|2173|`update_template`|
|POST|`/templates/{template_id}/delete`|2183|2220|`delete_template`|
|POST|`/templates/import`|2228|2265|`import_template_file`|
|POST|`/templates/import-docx`|2270|2307|`import_docx_template_file`|
|POST|`/senders`|2311|2348|`create_sender`|
|POST|`/senders/{sender_id}/daily-limit`|2362|2399|`update_sender_daily_limit`|
|POST|`/senders/{sender_id}/window`|2383|2420|`update_sender_window`|
|POST|`/senders/{sender_id}/settings`|2416|2453|`update_sender_settings`|
|POST|`/drafts/generate`|2496|2533|`generate_drafts`|
|POST|`/drafts/generate-batch`|2521|2558|`generate_drafts_batch`|
|POST|`/drafts/{draft_id}/approve`|2544|2581|`approve`|
|POST|`/drafts/bulk-approve`|2553|2590|`bulk_approve_drafts`|
|POST|`/drafts/bulk-delete`|2561|2598|`bulk_delete_drafts`|
|POST|`/drafts/{draft_id}/attachments`|2577|2614|`update_draft_attachments`|
|POST|`/drafts/{draft_id}/queue`|2610|2647|`queue`|
|POST|`/send/start`|2624|2661|`start_send_batch`|
|POST|`/queue/cancel`|2708|2745|`cancel_queue_items`|
|POST|`/queue/cancel-all`|2733|2770|`cancel_all_queue`|
|POST|`/queue/pause`|2751|2788|`pause_queue`|
|POST|`/queue/resume`|2762|2799|`resume_queue`|
|POST|`/drafts/{draft_id}/mark-replied`|2783|2820|`mark_replied`|
|POST|`/queue/process`|2799|2836|`process_queue_now`|
|GET|`/queue/handoff/status`|2809|2846|`queue_handoff_status`|
|POST|`/followups/scan`|2830|2867|`scan_followups_now`|
|POST|`/followups/generate-batch`|2836|2873|`generate_followup_batch`|
|POST|`/followup-rules`|2858|2895|`create_followup_rule`|
|POST|`/followup-cadence`|2869|2906|`update_followup_cadence`|
|POST|`/suppressions`|2893|2930|`add_suppression`|
|GET|`/tracking/open/{tracking_id}.png`|2906|2943|`open_tracking`|
|GET|`/reports/sending.xlsx`|2921|2958|`report`|
|GET|`/health`|2929|2966|`health`|
|GET|`/api/sync/bd-database/status`|2934|2971|`bd_database_sync_status`|

## 业务服务模块

- [address_book](../app/services/address_book.py)
- [app_settings](../app/services/app_settings.py)
- [batch_planner](../app/services/batch_planner.py)
- [bd_master_sync](../app/services/bd_master_sync.py)
- [bounce_scanner](../app/services/bounce_scanner.py)
- [delivery_guard](../app/services/delivery_guard.py)
- [delivery_outcome](../app/services/delivery_outcome.py)
- [docx_templates](../app/services/docx_templates.py)
- [domain_normalization](../app/services/domain_normalization.py)
- [draft_prep](../app/services/draft_prep.py)
- [email_quality](../app/services/email_quality.py)
- [feishu_native_reply](../app/services/feishu_native_reply.py)
- [followup_cadence](../app/services/followup_cadence.py)
- [idle](../app/services/idle.py)
- [importer](../app/services/importer.py)
- [inbox](../app/services/inbox.py)
- [linkedin_connections](../app/services/linkedin_connections.py)
- [linkedin_library_config](../app/services/linkedin_library_config.py)
- [linkedin_master_seed](../app/services/linkedin_master_seed.py)
- [linkedin_test_library](../app/services/linkedin_test_library.py)
- [mailer](../app/services/mailer.py)
- [no_go_companies](../app/services/no_go_companies.py)
- [nogo_feedback](../app/services/nogo_feedback.py)
- [nogo_seed_library](../app/services/nogo_seed_library.py)
- [power_awake](../app/services/power_awake.py)
- [queue](../app/services/queue.py)
- [queue_state](../app/services/queue_state.py)
- [render_validation](../app/services/render_validation.py)
- [reports](../app/services/reports.py)
- [secrets](../app/services/secrets.py)
- [sending_limits](../app/services/sending_limits.py)
- [signatures](../app/services/signatures.py)
- [suppression](../app/services/suppression.py)
- [template_targeting](../app/services/template_targeting.py)
- [templates](../app/services/templates.py)
- [unified_schema](../app/services/unified_schema.py)
