class VolunteerClaimReview
  class << self
    def tool_reviewer?(member, task)
      ids = Array(task.prerequisite_tool_ids).map(&:to_s).uniq
      return false if ids.empty? || !member&.valid_for_checkout_request?
      assignment = CheckoutApprover.find_by(member_id: member.id)
      return false unless assignment

      tools = Tool.where(:id.in => ids).to_a
      tools.size == ids.size && tools.all? do |tool|
        !tool.disabled? && assignment.can_approve_tool?(tool) && (member.status != 'pending' || tool.allow_pending)
      end
    end

    def authorized?(member, task)
      VolunteerAdministrationAuthorization.allowed?(member, task.shop_id) || tool_reviewer?(member, task)
    end

    # Use Mongo's millisecond precision even before an in-memory document is reloaded.
    def token(task)
      [task.id, task.claimed_by_id, task.claimed_at&.strftime('%s%L'),
       task.completed_at&.strftime('%s%L'), task.status].join('|')
    end

    def synchronize(task, expected = token(task))
      SlackDeliveryLease.with("volunteer:claim:#{task.id}") do |owned|
        task.reload
        raise Error::UnprocessableEntity.new('This claim has changed. Refresh it before continuing.') unless expected == token(task)
        owned.call
        yield
      end
    rescue SlackDeliveryLease::Busy
      raise Error::UnprocessableEntity.new('This claim is being updated. Refresh it before continuing.')
    end

    def decide!(task, member, decision, reason: nil, expected: token(task), channel: nil, allow_self_release: false)
      synchronize(task, expected) do
        member.reload
        yield if block_given?
        self_release = allow_self_release && decision == 'release' && task.status == 'claimed' && task.claimed_by_id == member.id
        staff = VolunteerAdministrationAuthorization.allowed?(member, task.shop_id)
        review = task.status == 'pending' && authorized?(member, task)
        raise Error::Forbidden.new unless self_release || staff || review
        raise Error::UnprocessableEntity.new('A reason is required') if %w[release reject].include?(decision) && reason.blank?

        case decision
        when 'verify'
          raise Error::Forbidden.new('You cannot verify your own task.') if task.claimed_by_id == member.id
          raise Error::UnprocessableEntity.new('This submission is no longer pending.') unless task.status == 'pending'
          raise Error::Forbidden.new('The claimant must be an active member.') unless task.claimed_by&.active_membership_status?
          task.complete!(member)
        when 'reject'
          task.reject_pending!(member, reason)
        when 'release'
          task.release!(member, reason, self_release: self_release, pending_review: review)
          announce_release(task, channel)
        else
          raise Error::UnprocessableEntity.new('Unknown review action')
        end
      end
      VolunteerClaimReminder.resolve!(task)
      task
    end

    def submit!(task, member)
      message, attachments = synchronize(task) do
        task.mark_pending!(member)
        text = "✅ *#{escape(member.fullname)}* completed task *#{escape(task.title)}* (#{task.display_number}) and is awaiting verification."
        [text, blocks(task, text)]
      end
      VolunteerClaimReminder.resolve!(task)
      Service::SlackConnector.send_slack_message(message, VolunteerCredit.pending_slack_channel, blocks: attachments)
    end

    def blocks(task, text)
      [{ type: 'section', text: { type: 'mrkdwn', text: text.first(3000) } },
       { type: 'actions', elements: [{ type: 'button', action_id: 'volunteer_review_open',
         text: { type: 'plain_text', text: 'Review claim' }, value: token(task) }] }]
    end

    def escape(value)
      value.to_s.gsub('&', '&amp;').gsub('<', '&lt;').gsub('>', '&gt;')
    end

    def announce_release(claim, channel)
      task = claim.child_task? ? (claim.parent_task || claim) : claim
      today = VolunteerTask.business_date
      earliest = task.currently_cooling_down?(date: today) ? task.next_available : today
      availability = if task.status == 'cancelled'
        'The bounty is closed.'
      elsif earliest == today && task.weekday_available?(date: today)
        "The task is free to claim again with `/volunteer claim #{task.task_number}`."
      else
        date = (0..6).map { |offset| earliest + offset }.find { |day| task.weekday_available?(date: day) }
        "The task is free to claim again on #{date.strftime('%A, %B %d')}."
      end
      destination = channel.to_s.match?(/\A[CG][A-Z0-9]+\z/) ? channel : VolunteerCredit.pending_slack_channel
      Service::SlackConnector.send_slack_message("🔓 *#{escape(task.title)}* (#{task.display_number}) was released. #{availability}", destination)
    rescue => error
      Service::ErrorReporter.notify(error)
    end
  end
end
