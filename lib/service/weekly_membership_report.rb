module Service
  # The Saturday membership report, posted to two channels. It only reads, and it never sends a
  # member a message of their own.
  #
  # - The membership channel, which is open: who is due to renew, with names and dates only.
  #   Nothing about billing or status may be added to it.
  # - Members Relations: recent expirations, totals and rentals past their expiration.
  #
  # Records are read with pluck, so no Member document is instantiated: loading one can save
  # it (Member#verify_group_expiry runs after_initialize).
  class WeeklyMembershipReport
    TITLE = 'Weekly Membership Report'.freeze
    RENEWALS_TITLE = 'Renewal Reminders'.freeze
    TIME_ZONE = 'America/New_York'.freeze
    WINDOW = 14.days
    # Slack's limits are 3,000 characters in a section and 50 blocks in a message. The message
    # total is our own cap, to stay well inside what chat.postMessage accepts.
    SECTION_LIMIT = 3_000
    BLOCK_LIMIT = 50
    MESSAGE_LIMIT = 35_000
    NAME_LIMIT = 150

    MemberRow = Struct.new(:id, :firstname, :lastname, :expiration, :subscription, :subscription_id, :group_name)
    MEMBER_FIELDS = %i[_id firstname lastname expirationTime subscription subscription_id groupName].freeze

    class DeliveryError < StandardError; end

    def self.report_day?(now = Time.current)
      now.in_time_zone(TIME_ZONE).saturday?
    end

    # Posts the report and returns how many messages were sent: one per channel with something
    # to show, more only when a list is too long for a single message. Each channel is built and
    # posted on its own, so a failure in one (the bot not being in it, say) does not stop the
    # other; the failures are raised together afterwards.
    def self.run!(now: Time.current)
      report = new(now: now)
      sent = 0
      failures = []
      [
        [::Service::SlackConnector.membership_channel, :renewal_messages],
        [::Service::SlackConnector.members_relations_channel, :staff_messages]
      ].each do |channel, messages|
        report.public_send(messages).each do |blocks|
          ::Service::SlackConnector.send_slack_message(blocks, channel)
          sent += 1
        end
      rescue StandardError => error
        failures << "#{channel}: #{error.message}"
      end
      raise DeliveryError, "Weekly membership report failed for #{failures.join('; ')}" if failures.any?

      sent
    end

    def initialize(now: Time.current)
      @now = now
      # Whole seconds, as Service::Analytics::Members.summary_counts compares them.
      @now_ms = now.to_i * 1000
      @window_ms = WINDOW.to_i * 1000
    end

    # Block Kit block lists, one per Slack message, for the open membership channel.
    def renewal_messages
      paginate(RENEWALS_TITLE, [renewals_section, rental_renewals_section])
    end

    # The same, for Members Relations.
    def staff_messages
      paginate(TITLE, [expired_section, totals_section, past_rentals_section])
    end

    private

    attr_reader :now, :now_ms, :window_ms

    def renewals_section
      lines = lines_for(renewals, :member_id) do |row|
        "• #{member_link(row.id, row.firstname, row.lastname)} - #{date(row.expiration)}"
      end
      section("Renewals due in the next 14 days (#{lines.size})", lines)
    end

    def expired_section
      rows = member_rows(
        ::Service::Analytics::Members.query_not_landlord.where(
          :expirationTime.gte => now_ms - window_ms,
          :expirationTime.lt => now_ms,
          :status.nin => %w[revoked suspended]
        )
      )
      lines = lines_for(rows.sort_by { |row| row.expiration.to_i }, :member_id) do |row|
        billing = subscribed?(row) ? 'subscription (check payment)' : 'no subscription'
        "• #{member_link(row.id, row.firstname, row.lastname)} - membership expired #{date(row.expiration)} - #{billing}"
      end
      section("Expired in the last 14 days (#{lines.size})", lines)
    end

    # The same numbers as the admin dashboard, split into groups that do not overlap. What is
    # left over (earned or household-covered memberships that expire within 14 days) is shown
    # rather than folded into another group.
    def totals_section
      counts = ::Service::Analytics::Members.summary_counts(now: now.to_time)
      return if counts.values_at(:total_members, :new_members, :lost_members).all?(&:zero?)

      prepaid = ::Service::Analytics::Members.query_good_standing_members.where(
        :expirationTime.gt => now_ms + window_ms,
        :subscription_id => nil,
        :subscription.ne => true
      ).count
      other = counts[:total_members] - counts[:subscribed_members] - renewals.size - prepaid

      lines = [
        "Active members: #{counts[:total_members]}",
        "On subscription: #{counts[:subscribed_members]}",
        "Renewing soon: #{renewals.size}",
        "Prepaid (no subscription, more than 14 days left): #{prepaid}"
      ]
      if other.positive?
        lines << "Not in the three groups above: #{other} (earned or household memberships expiring within 14 days)"
      end
      lines << "Past month: #{counts[:new_members]} gained, #{counts[:lost_members]} lost"
      section('Totals', lines)
    end

    # Both rental sections look only at rentals still `active`. Vacating and
    # awaiting-verification rentals are RentalVacatingCheckJob's report, and cancelled or
    # denied ones are over.
    def rental_renewals_section
      # A subscription renews a rental by itself, and a subscribed Rental carries its
      # subscription_id.
      upcoming = active_rentals(:expiration.gte => now_ms, :expiration.lte => now_ms + window_ms)
                 .reject { |rental| rental[4].present? }
      lines = rental_lines(upcoming) do |member, number, expiration, _subscription_id|
        "• #{member} - rental #{number} - #{date(expiration)}"
      end
      section("Rental renewals due in the next 14 days (#{lines.size})", lines)
    end

    def past_rentals_section
      lines = rental_lines(active_rentals(:expiration.lt => now_ms)) do |member, number, expiration, subscription_id|
        issue = ' - subscription issue' if subscription_id.present?
        "• #{member} - rental #{number} expired #{date(expiration)}#{issue}"
      end
      section("Rentals past expiration (#{lines.size})", lines)
    end

    # [id, member_id, number, expiration, subscription_id] rows, soonest expiration first.
    def active_rentals(expiring)
      ::Rental.where(status: 'active').where(expiring)
              .pluck(:_id, :member_id, :number, :expiration, :subscription_id)
              .sort_by { |rental| rental[3].to_i }
    end

    # Looks up each rental's member and yields the parts of its line. A rental whose member is
    # gone is reported and left out.
    def rental_lines(rentals)
      names = ::Member.unscoped.where(:id.in => rentals.map { |rental| rental[1] }.compact)
                      .pluck(:_id, :firstname, :lastname)
                      .to_h { |id, firstname, lastname| [id, [firstname, lastname]] }

      lines_for(rentals, :rental_id) do |id, member_id, number, expiration, subscription_id|
        firstname, lastname = names[member_id]
        if firstname.nil? && lastname.nil?
          report_skipped('rental has no member', rental_id: id.to_s)
          next
        end
        # The "Landlord Fob" system record, excluded the same way analytics excludes it.
        next if firstname == 'Landlord' || lastname == 'Fob'

        yield member_link(member_id, firstname, lastname), escape(number.to_s), expiration, subscription_id
      end
    end

    # Active memberships expiring within the window that nothing will renew by itself.
    def renewals
      @renewals ||= begin
        earned = ::EarnedMembership.where(:status.ne => 'suspended').pluck(:member_id).to_set
        rows = member_rows(
          ::Service::Analytics::Members.query_good_standing_members.where(
            :expirationTime.gte => now_ms,
            :expirationTime.lte => now_ms + window_ms
          )
        )
        rows.reject { |row| subscribed?(row) || earned.include?(row.id) }
            .sort_by { |row| row.expiration.to_i }
      end
    end

    def member_rows(criteria)
      criteria.pluck(*MEMBER_FIELDS).map { |values| MemberRow.new(*values) }
    end

    # Member#active_membership_subscription? without loading the member: their own
    # subscription, or their household's.
    def subscribed?(row)
      row.subscription == true || row.subscription_id.present? ||
        subscribed_households.include?(row.group_name.to_s)
    end

    def subscribed_households
      @subscribed_households ||= ::Group.all.pluck(:groupName, :subscription, :subscription_id)
        .select { |_, subscription, subscription_id| subscription == true || subscription_id.present? }
        .map { |group_name, _, _| group_name.to_s }
        .to_set
    end

    # One line per record. A record that cannot be rendered is reported and left out, so it
    # never stops the report.
    def lines_for(records, id_key)
      records.filter_map do |record|
        yield record
      rescue StandardError => error
        id = record.is_a?(MemberRow) ? record.id : record.first
        report_skipped("#{error.class}: #{error.message}", id_key => id.to_s)
        nil
      end
    end

    def report_skipped(reason, context)
      ::Service::ErrorReporter.notify("Weekly membership report skipped a record: #{reason}", context: context)
    end

    def member_link(id, firstname, lastname)
      name = "#{firstname} #{lastname}".strip.truncate(NAME_LIMIT)
      "<#{Rails.configuration.x.app_base_url}/members/#{id}|#{escape(name)}>"
    end

    def escape(text)
      text.gsub('&', '&amp;').gsub('<', '&lt;').gsub('>', '&gt;')
    end

    def date(milliseconds)
      Time.at(milliseconds / 1000).in_time_zone(TIME_ZONE).strftime('%B %-d, %Y')
    end

    # Section blocks holding the title and lines, split between lines to fit Slack's limit.
    # Nothing at all when there are no lines.
    def section(title, lines)
      return if lines.empty?

      texts = lines.each_with_object(["*#{title}*"]) do |line, chunks|
        if chunks.last.length + line.length + 1 > SECTION_LIMIT
          chunks << line.truncate(SECTION_LIMIT)
        else
          chunks[-1] = "#{chunks.last}\n#{line}"
        end
      end
      texts.map { |text| { type: 'section', text: { type: 'mrkdwn', text: text } } }
    end

    # Splits the sections' blocks into messages under the title; none when there are no blocks.
    def paginate(title, sections)
      blocks = sections.flatten.compact
      return [] if blocks.empty?

      pages = [[header(title)]]
      blocks.each do |block|
        page = pages.last
        length = page.sum { |item| item[:text][:text].length }
        if page.size >= BLOCK_LIMIT || length + block[:text][:text].length > MESSAGE_LIMIT
          pages << [header("#{title} (continued)")]
        end
        pages.last << block
      end
      pages
    end

    def header(text)
      { type: 'header', text: { type: 'plain_text', text: text } }
    end
  end
end
