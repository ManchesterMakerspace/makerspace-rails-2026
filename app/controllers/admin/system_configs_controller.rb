class Admin::SystemConfigsController < AdminController

  # Keys that can be toggled as boolean flags
  FLAG_KEYS = [
    SystemConfig::SLACK_SYNC_ENABLED,
    SystemConfig::SLACK_PROFILE_SYNC_ENABLED,
    'volunteer_bounty_token_enabled',
    'require_totp_admin',
    'require_totp_board',
    'require_totp_rm',
    SystemConfig::SIGNUP_LOCKOUT_ENABLED,
    *SystemConfig::GIFT_CERTIFICATE_FLAGS,
    SystemConfig::FOB_REMINDER_ENABLED,
    SystemConfig::SIGNUP_REMINDER_ENABLED,
    SystemConfig::WEEKLY_MEMBERSHIP_REPORT_ENABLED,
    SystemConfig::WEEKLY_USAGE_REPORT_ENABLED,
  ].freeze

  # Keys that can be updated as plain string values
  SETTING_KEYS = [
    'member_orientation_url',
    'gift_certificate_authorized_by',
    'checkout_expiration_notice_days',
    'ticket_open_limit',
    # Slack channels
    'slack_channel_treasurer',
    'slack_channel_rm',
    'slack_channel_admin',
    'slack_channel_logs',
    'slack_channel_tickets',
    'slack_channel_new_members',
    'slack_channel_membership',
    'slack_channel_upcoming_events',
    'volunteer_pending_slack_channel',
    # Volunteer settings
    'volunteer_credits_per_discount',
    'volunteer_max_discounts_per_year',
    'volunteer_discount_id',
    'volunteer_task_max_credit',
    'ticket_bounty_max_credit',
    'volunteer_bounty_token',
    'volunteer_rolling_days',
    'volunteer_leaderboard_top',
    # Reservation settings
    'reservation_token',
    # Security settings
    'devise_timeout_minutes',
    # Job schedule
    SystemConfig::CHANNEL_CACHE_REFRESH_DAY,
    SystemConfig::CARD_EXPIRATION_CHECK_DAY,
    SystemConfig::GARBAGE_COLLECT_DAY,
    # Member reminder emails
    SystemConfig::FOB_REMINDER_DAYS,
    SystemConfig::SIGNUP_REMINDER_DAYS,
    # Slack Identity Conflicts page scan size (edited from that page)
    SystemConfig::SLACK_CONFLICT_SCAN_SIZE,
  ].freeze

  ALL_EDITABLE_KEYS = (FLAG_KEYS + SETTING_KEYS).freeze

  # GET /api/admin/system_configs
  def index
    flags = {
      slack_sync_enabled:             SystemConfig.enabled?(SystemConfig::SLACK_SYNC_ENABLED),
      slack_profile_sync_enabled:     SystemConfig.enabled?(SystemConfig::SLACK_PROFILE_SYNC_ENABLED),
      volunteer_bounty_token_enabled: SystemConfig.enabled?('volunteer_bounty_token_enabled'),
      require_totp_admin:             SystemConfig.enabled?('require_totp_admin'),
      require_totp_board:             SystemConfig.enabled?('require_totp_board'),
      require_totp_rm:                SystemConfig.enabled?('require_totp_rm'),
      signup_lockout_enabled:         SystemConfig.enabled?(SystemConfig::SIGNUP_LOCKOUT_ENABLED),
      gift_certificate_purchase_enabled: SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED),
      gift_certificate_redemption_enabled: SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED),
      fob_reminder_enabled:           SystemConfig.enabled?(SystemConfig::FOB_REMINDER_ENABLED),
      signup_reminder_enabled:        SystemConfig.enabled?(SystemConfig::SIGNUP_REMINDER_ENABLED),
      weekly_membership_report_enabled: SystemConfig.enabled?(SystemConfig::WEEKLY_MEMBERSHIP_REPORT_ENABLED),
      weekly_usage_report_enabled:      SystemConfig.enabled?(SystemConfig::WEEKLY_USAGE_REPORT_ENABLED),
    }

    jobs = SystemConfig::JOB_KEYS.map do |job_key, task_name|
      status = SystemConfig.job_status(job_key)
      {
        key:             job_key,
        task:            task_name,
        last_run_at:     status&.dig(:last_run_at),
        last_run_status: status&.dig(:last_run_status)
      }.tap do |job|
        if job_key == 'google_events_sync' && GoogleEvent.calendar_id
          key = EventsCalendar::Sync.snapshot_key(GoogleEvent.calendar_id)
          job[:snapshot_at] = SystemConfig.get(key)
          job[:refresh_error] = SystemConfig.get("#{key}_error").presence
        end
      end
    end

    slack = {
      slack_channel_upcoming_events: SystemConfig.get('slack_channel_upcoming_events').presence || 'upcoming-events',
      slack_channel_treasurer:          SystemConfig.get('slack_channel_treasurer')          || 'treasurer',
      slack_channel_rm:                 Service::SlackConnector.resource_managers_channel,
      slack_channel_admin:              Service::SlackConnector.members_relations_channel,
      slack_channel_tickets: SystemConfig.slack_tickets_channel,
      slack_channel_logs:               SystemConfig.get('slack_channel_logs')               || 'interface-logs',
      slack_channel_new_members:        SystemConfig.get('slack_channel_new_members')        || 'new_members',
      volunteer_pending_slack_channel:  SystemConfig.get('volunteer_pending_slack_channel')  || 'general',
      slack_channel_membership:         Service::SlackConnector.membership_channel,
      channel_cache:                     Service::SlackChannelCache.status,
    }

    volunteer = {
      volunteer_credits_per_discount:   SystemConfig.get('volunteer_credits_per_discount')   || '8',
      volunteer_max_discounts_per_year: SystemConfig.get('volunteer_max_discounts_per_year') || '2',
      volunteer_discount_id:            SystemConfig.get('volunteer_discount_id')             || '',
      volunteer_task_max_credit:        SystemConfig.get('volunteer_task_max_credit')         || '2.0',
      ticket_bounty_max_credit:         SystemConfig.get('ticket_bounty_max_credit')          || '2.0',
      volunteer_bounty_token:           SystemConfig.get('volunteer_bounty_token')            || '',
      volunteer_rolling_days:           SystemConfig.get('volunteer_rolling_days')           || '90',
      volunteer_leaderboard_top:        SystemConfig.get('volunteer_leaderboard_top')        || '10',
    }

    totp = {
      require_totp_admin: SystemConfig.enabled?('require_totp_admin'),
      require_totp_board: SystemConfig.enabled?('require_totp_board'),
      require_totp_rm:    SystemConfig.enabled?('require_totp_rm'),
    }

    security = {
      ticket_open_limit: FixTicketService.limit,
      devise_timeout_minutes: SystemConfig.get('devise_timeout_minutes') || '30',
    }

    reservation = {
      reservation_token: SystemConfig.get('reservation_token') || '',
    }

    job_schedule = {
      channel_cache_refresh_day: SystemConfig.get(SystemConfig::CHANNEL_CACHE_REFRESH_DAY) || '1',
      card_expiration_check_day:       SystemConfig.get(SystemConfig::CARD_EXPIRATION_CHECK_DAY)       || '1',
      garbage_collect_day:             SystemConfig.get(SystemConfig::GARBAGE_COLLECT_DAY)             || '1',
    }

    reminders = {
      fob_reminder_days:    SystemConfig.reminder_days(SystemConfig::FOB_REMINDER_DAYS).to_s,
      signup_reminder_days: SystemConfig.reminder_days(SystemConfig::SIGNUP_REMINDER_DAYS).to_s,
    }

    render json: {
      member_orientation_url: SystemConfig.member_orientation_url,
      gift_certificate_authorized_by: SystemConfig.gift_certificate_authorized_by,
      checkout: { checkout_expiration_notice_days: CheckoutExpirationNotice.advance_days, can_manage: is_admin? },
      flags:     flags,
      jobs:      jobs,
      slack:     slack,
      volunteer: volunteer,
      totp:      totp,
      security:  security,
      reservation: reservation,
      job_schedule: job_schedule,
      reminders: reminders,
    }, status: :ok
  end

  def gift_certificate_readiness
    response.set_header('Cache-Control', 'private, no-store')
    render json: GiftCertificates::Readiness.new.report
  end

  # PUT /api/admin/system_configs/update_flag
  # Toggle a boolean feature flag
  def update_flag
    key   = params[:key]
    value = params[:value]

    unless FLAG_KEYS.include?(key)
      render json: { error: "Unknown flag key: #{key}" }, status: :unprocessable_content and return
    end

    if SystemConfig::GIFT_CERTIFICATE_FLAGS.include?(key)
      raise Error::Forbidden.new unless is_admin?
      unless [true, false, 'true', 'false'].include?(value)
        render json: { error: 'Choose on or off.' }, status: :unprocessable_content and return
      end
      if value.to_s == 'true'
        readiness = GiftCertificates::Readiness.new
        blockers = key == SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED ? readiness.purchase_blockers : readiness.redemption_blockers
        if blockers.any?
          render json: { error: blockers.join(' ') }, status: :unprocessable_content and return
        end
      end
    end

    old_value = SystemConfig.enabled?(key).to_s
    SystemConfig.set(key, value)

    Service::AuditLogger.log(
      log_type:      'portal',
      event_type:    'portal_setting_changed',
      resource_type: 'SystemConfig',
      resource_id:   BSON::ObjectId.new, # SystemConfig has no document ID — generate one for the log
      actor:         current_member,
      field_changes: { key => [old_value, value.to_s] },
      slack_channel: ::Service::SlackConnector.logs_channel
    )

    render json: { key: key, value: value }, status: :ok
  end

  # PUT /api/admin/system_configs/update_setting
  # Update a plain string setting value.
  # Special case: volunteer_discount_id changes post Slack notifications to
  # the logs and treasurer channels for full audit transparency.
  def update_setting
    key   = params[:key]
    value = params[:value].to_s.strip

    unless SETTING_KEYS.include?(key)
      render json: { error: "Unknown setting key: #{key}" }, status: :unprocessable_content and return
    end

    if slack_channel_setting?(key)
      value = Service::SlackChannelCache.normalize_name(value)
      Service::SlackChannelCache.lookup(
        value,
        refresh_on_miss: !Rails.env.test?
      ) if value.present?
    end

    old_value = SystemConfig.get(key).to_s
    return unless valid_setting_value?(key, value)

    if key == 'volunteer_discount_id'
      SystemConfig.set(key, value)
      notify_volunteer_discount_changed(old_value.presence, value.presence)
    else
      SystemConfig.set(key, value)
    end

    # A scan in progress was started with the old piece size; start the next one with the new size.
    Service::SlackUserSync.clear_live_conflicts_cache if key == SystemConfig::SLACK_CONFLICT_SCAN_SIZE
    FixTicketSlackCanvasSyncJob.enqueue_for if %w[slack_channel_tickets slack_channel_rm].include?(key)

    # Audit log goes to logs channel for all setting changes.
    # volunteer_discount_id also posts to treasurer via notify_volunteer_discount_changed above —
    # that post is intentionally left in place for treasurer visibility.
    Service::AuditLogger.log(
      log_type:      'portal',
      event_type:    'portal_setting_changed',
      resource_type: 'SystemConfig',
      resource_id:   BSON::ObjectId.new,
      actor:         current_member,
      field_changes: { key => [old_value, value] },
      slack_channel: ::Service::SlackConnector.logs_channel
    )

    value = SystemConfig.member_orientation_url.to_s if key == 'member_orientation_url'
    value = SystemConfig.gift_certificate_authorized_by if key == 'gift_certificate_authorized_by'
    render json: { key: key, value: value }, status: :ok
  end

  # POST /api/admin/system_configs/run_job
  def run_job
    job_key = params[:key]

    unless SystemConfig::JOB_KEYS.key?(job_key)
      render json: { error: "Unknown job: #{job_key}" }, status: :unprocessable_content and return
    end

    raise Error::Forbidden.new('Only admins may run checkout expiration notices') if job_key == 'checkout_expiration_notice' && !is_admin?
    case job_key
    when 'google_events_sync' then GoogleEventsSyncJob.perform_later
    when 'checkout_expiration_notice' then CheckoutExpirationNoticeJob.perform_later
    when 'slack_sync'      then SlackSyncJob.perform_later
    when 'slack_profile_sync' then SlackProfileSyncJob.perform_later
    when 'slack_channel_cache' then SlackChannelCacheRefreshJob.perform_later
    when 'member_review'   then MemberReviewJob.perform_later
    when 'invoice_review'  then InvoiceReviewJob.perform_later
    when 'garbage_collect' then GarbageCollectJob.perform_later
    when 'db_backup'       then DatabaseBackupJob.perform_later
    when 'card_expiration_check' then CardExpirationCheckJob.perform_later
    when 'reservation_canvas_rebuild'
      ReservationSlackCanvasRebuildJob.perform_later
    when 'reservation_slack_announcements'
      ReservationSlackAnnouncementJob.perform_later
    when 'member_provisioning_reconciliation'
      MemberProvisioningReconciliationJob.perform_later
    when 'volunteer_event_reminder'
      VolunteerEventReminderJob.perform_later
    when 'membership_expiration_notice'
      MembershipExpirationNoticeJob.perform_later
    when 'member_reminders'
      MemberReminderJob.perform_later
    when 'checkout_request_reminder'
      CheckoutRequestReminderJob.perform_later
    when 'checkout_request_digest'
      CheckoutRequestDigestJob.perform_later
    when 'rental_vacating_check'
      RentalVacatingCheckJob.perform_later
    when 'weekly_membership_report'
      WeeklyMembershipReportJob.perform_later
    when 'weekly_usage_report'
      WeeklyUsageReportJob.perform_later
    end

    render json: { message: "#{job_key} enqueued successfully" }, status: :ok
  end

  private

  def slack_channel_setting?(key)
    key.start_with?("slack_channel_") ||
      key == "volunteer_pending_slack_channel"
  end

  # Posts to logs and treasurer channels when the volunteer discount setting changes.
  # Fetches discount descriptions from Braintree for a human-readable audit trail.
  # Note: the audit log entry is written separately in update_setting above.
  def notify_volunteer_discount_changed(old_id, new_id)
    gateway   = ::Service::BraintreeGateway.connect_gateway
    discounts = gateway.discount.all

    old_desc   = describe_discount(discounts, old_id)
    new_desc   = describe_discount(discounts, new_id)
    admin_name = current_member&.fullname || 'Unknown Admin'

    message = "⚙️ Volunteer discount setting changed by *#{admin_name}*: " \
              "*#{old_desc}* → *#{new_desc}*"

    ::Service::SlackConnector.send_slack_message(message, ::Service::SlackConnector.logs_channel)
    ::Service::SlackConnector.send_slack_message(message, ::Service::SlackConnector.treasurer_channel)
  rescue => e
    Service::ErrorReporter.notify(e)
  end

  def valid_setting_value?(key, value)
    if key == 'gift_certificate_authorized_by'
      raise Error::Forbidden.new unless is_admin?
      printable = value.encode('Windows-1252', undef: :replace, replace: '').bytesize == value.length
      return true if params[:value].is_a?(String) && value.length <= 80 && !params[:value].match?(/[[:cntrl:]]/) && printable

      render json: { error: 'Use one line of up to 80 printable Western European characters.' }, status: :unprocessable_content
      return false
    end
    if key == 'member_orientation_url'
      raise Error::Forbidden.new unless is_admin?
      return true if value.empty? || SystemConfig.valid_orientation_url?(value)

      render json: { error: 'Enter an HTTP or HTTPS URL without credentials, or clear the field.' }, status: :unprocessable_content
      return false
    end
    if key == 'checkout_expiration_notice_days'
      raise Error::Forbidden.new('Only admins may change checkout expiration notices') unless is_admin?
      return true if value.match?(/\A\d+\z/) && value.to_i >= 4
      render json: { error: 'Advance notice must be a whole number of at least 4 days' }, status: :unprocessable_entity
      return false
    end
    if key == 'ticket_bounty_max_credit'
      amount = Float(value, exception: false)
      return true if amount && amount.finite? && amount >= 0.5
      render json: { error: 'Ticket bounty maximum must be a finite number of at least 0.5 credits' }, status: :unprocessable_entity
      return false
    end
    if key == 'ticket_open_limit'
      raise Error::Forbidden.new unless current_member.role == 'admin'
      return true if value.match?(/\A[1-9]\d*\z/)
      render json: { error: 'ticket_open_limit must be a positive integer' }, status: :unprocessable_entity
      return false
    end
    if key == SystemConfig::SLACK_CONFLICT_SCAN_SIZE
      min = SystemConfig::SLACK_CONFLICT_SCAN_SIZE_MIN
      max = SystemConfig::SLACK_CONFLICT_SCAN_SIZE_MAX
      return true if value.match?(/\A\d+\z/) && value.to_i.between?(min, max)
      render json: { error: "Slack accounts per scan step must be a whole number from #{min} to #{max}" },
             status: :unprocessable_entity
      return false
    end
    if [SystemConfig::FOB_REMINDER_DAYS, SystemConfig::SIGNUP_REMINDER_DAYS].include?(key)
      return true if value.match?(/\A\d+\z/) && value.to_i.between?(1, SystemConfig::REMINDER_DAYS_MAX)
      render json: { error: "Reminder days must be a whole number from 1 to #{SystemConfig::REMINDER_DAYS_MAX}" },
             status: :unprocessable_entity
      return false
    end
    return true unless key == 'devise_timeout_minutes'

    timeout_minutes = Integer(value)
    return true if timeout_minutes.positive?

    raise ArgumentError, 'must be greater than 0'
  rescue ArgumentError
    render json: { error: 'devise_timeout_minutes must be a positive whole number of minutes' },
           status: :unprocessable_entity
    false
  end

  # Returns a human-readable label for a Braintree discount ID.
  # Falls back to "No Credit" when id is blank, or the raw ID if not found.
  def describe_discount(discounts, discount_id)
    return 'No Credit' if discount_id.blank?
    found = discounts.find { |d| d.id == discount_id }
    return discount_id unless found
    (found.description.presence || found.name.presence || discount_id)
  end
end
