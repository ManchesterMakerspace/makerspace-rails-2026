class SystemConfig
  include Mongoid::Document
  include VolunteerFeedSource
  updates_volunteer_feed :leaderboard, 'key', 'value' do
    key == 'volunteer_leaderboard_top' || key_was == 'volunteer_leaderboard_top'
  end
  include Mongoid::Timestamps

  store_in collection: "system_configs"

  field :key,         type: String
  field :value,       type: String  # stored as string, cast on read
  field :last_run_at, type: Time
  field :last_run_status, type: String  # "success" | "failure"

  index({ key: 1 }, { unique: true })

  def self.gift_certificate_authorized_by
    get('gift_certificate_authorized_by').to_s.strip.presence || 'Manchester Makerspace'
  end

  def self.member_orientation_url
    [get('member_orientation_url'), ENV['MEMBER_ORIENTATION_URL']].map { |url| url.to_s.strip }
      .find { |url| valid_orientation_url?(url) }
  end

  def self.valid_orientation_url?(url)
    return false unless url.match?(%r{\Ahttps?://}i) && !url.match?(/[[:space:]<>|\\]/)
    uri = URI.parse(url)
    uri.host.present? && uri.userinfo.nil? && uri.port.between?(1, 65_535)
  rescue URI::Error
    false
  end

  SLACK_SYNC_ENABLED = "slack_sync_enabled"
  SLACK_PROFILE_SYNC_ENABLED = "slack_profile_sync_enabled"
  SIGNUP_LOCKOUT_ENABLED = "signup_lockout_enabled"
  GIFT_CERTIFICATE_PURCHASE_ENABLED = 'gift_certificate_purchase_enabled'
  GIFT_CERTIFICATE_REDEMPTION_ENABLED = 'gift_certificate_redemption_enabled'
  GIFT_CERTIFICATE_FLAGS = [GIFT_CERTIFICATE_PURCHASE_ENABLED, GIFT_CERTIFICATE_REDEMPTION_ENABLED].freeze

  # Member reminder emails (Service::MemberReminders). Both flags default to off, so the job
  # can be deployed and scheduled before it sends anything. The "days" settings are days after
  # the first payment / the signup that the first reminder waits (default 7, so day 8).
  FOB_REMINDER_ENABLED = "fob_reminder_enabled"
  SIGNUP_REMINDER_ENABLED = "signup_reminder_enabled"
  FOB_REMINDER_DAYS = "fob_reminder_days"
  SIGNUP_REMINDER_DAYS = "signup_reminder_days"
  REMINDER_DAYS_DEFAULT = 7
  REMINDER_DAYS_MAX = 14

  # The Saturday membership report (Service::WeeklyMembershipReport), to the membership and
  # Members Relations channels.
  # Off by default, so nothing is posted until an admin turns it on.
  WEEKLY_MEMBERSHIP_REPORT_ENABLED = "weekly_membership_report_enabled"

  # The Wednesday usage count for the membership channel (Service::WeeklyUsageReport). Off by default.
  WEEKLY_USAGE_REPORT_ENABLED = "weekly_usage_report_enabled"

  # The Slack Identity Conflicts page scans Slack's user directory in pieces (Service::SlackUserSync).
  # This is how many Slack accounts one piece checks at most; a smaller number is gentler on Slack and
  # the server (and slower overall), so an admin lowers it from that page if the scan still fails.
  SLACK_CONFLICT_SCAN_SIZE = "slack_conflict_scan_size"
  SLACK_CONFLICT_SCAN_SIZE_DEFAULT = 200
  SLACK_CONFLICT_SCAN_SIZE_MIN = 10
  SLACK_CONFLICT_SCAN_SIZE_MAX = 500

  # Heroku Scheduler has no native monthly cadence, so these jobs run daily
  # via a rake task that only does real work on the configured day of month.
  CHANNEL_CACHE_REFRESH_DAY = "channel_cache_refresh_day"
  CARD_EXPIRATION_CHECK_DAY = "card_expiration_check_day"
  GARBAGE_COLLECT_DAY = "garbage_collect_day"

  JOB_KEYS = {
    'google_events_sync' => 'google_events:sync',
    "checkout_expiration_notice" => "checkout_expiration_notice",
    "slack_sync"      => "slack:sync_users",
    "slack_profile_sync" => "slack:sync_profiles",
    "slack_channel_cache" => "slack:refresh_public_channel_cache",
    "member_review"   => "member_review",
    "invoice_review"  => "invoice_review",
    "garbage_collect" => "gc",
    "db_backup"       => "backup",
    "card_expiration_check" => "card_expiration_check",
    "reservation_canvas_rebuild" => "reservations:rebuild_slack_canvases",
    "reservation_slack_announcements" => "reservation_slack_announcements",
    "member_provisioning_reconciliation" => "member_provisioning_reconciliation",
    "volunteer_event_reminder" => "volunteer_event_reminder",
    "membership_expiration_notice" => "membership_expiration_notice",
    "member_reminders" => "member_reminders",
    "checkout_request_reminder" => "checkout_request_reminder",
    "checkout_request_digest" => "checkout_request_digest",
    "rental_vacating_check" => "rental_vacating_check",
    "weekly_membership_report" => "weekly_membership_report",
    "weekly_usage_report" => "weekly_usage_report"
  }.freeze

  def self.get(key)
    find_by(key: key)&.value
  end

  # A saved blank value explicitly disables publication; only an absent override
  # uses the environment. Never substitute a default Slack channel.
  def self.slack_tickets_channel
    (get('slack_channel_tickets') || ENV['SLACK_TICKETS_CHANNEL']).to_s.strip
  end

  def self.set(key, value)
    record = find_or_initialize_by(key: key)
    record.value = value.to_s
    record.save!
    record
  end

  # Heroku Scheduler has no monthly cadence -- a "monthly" job is scheduled
  # to run daily and calls this to no-op except on its configured day.
  def self.scheduled_day_matches?(key, default: 1)
    configured_day = get(key).presence&.to_i || default
    Date.current.day == configured_day
  end

  def self.enabled?(key)
    get(key).to_s.downcase == "true"
  end

  # Whole days from REMINDER_DAYS_DEFAULT when unset or out of range, so a bad stored value
  # can never push the second reminder past the 30-day cutoff.
  def self.reminder_days(key)
    value = get(key).to_s.strip
    return REMINDER_DAYS_DEFAULT unless value.match?(/\A\d+\z/) && value.to_i.between?(1, REMINDER_DAYS_MAX)

    value.to_i
  end

  # Slack accounts one piece of the conflict scan checks. Falls back to the default when unset or out of range,
  # so a bad stored value can never make a piece too large (or zero).
  def self.slack_conflict_scan_size
    value = get(SLACK_CONFLICT_SCAN_SIZE).to_s.strip
    return SLACK_CONFLICT_SCAN_SIZE_DEFAULT unless value.match?(/\A\d+\z/) &&
                                                   value.to_i.between?(SLACK_CONFLICT_SCAN_SIZE_MIN, SLACK_CONFLICT_SCAN_SIZE_MAX)

    value.to_i
  end

  def self.record_run(job_key, success:)
    record = find_or_initialize_by(key: "job_status_#{job_key}")
    record.last_run_at     = Time.now
    record.last_run_status = success ? "success" : "failure"
    record.save!
  end

  def self.job_status(job_key)
    record = find_by(key: "job_status_#{job_key}")
    return nil unless record
    {
      last_run_at:     record.last_run_at,
      last_run_status: record.last_run_status
    }
  end
end
