# One receipt per claim generation. Slack's returned channel is the editable DM.
class VolunteerClaimReminder
  class << self
    def resolve!(task)
      pending = VolunteerTask.where(id: task.id, 'claimant_reminders.closed' => false).first
      run(pending, Time.current, deliver: false) if pending
    end

    # Hold the sender's lease through the delete so an in-flight post cannot
    # create a new reminder after we read the last receipt.
    def with_task_destruction(task)
      with_delivery_lease(task) do |owned|
        finalize_before_destruction!(task, owned)
        owned.call
        yield
      end
    rescue SlackDeliveryLease::Busy, Redis::BaseError => error
      destruction_unavailable!(error)
    end

    def run(task, now, deliver: true)
      with_delivery_lease(task) do |owned|
        task.reload
        receipts = task.claimant_reminders.deep_dup
        current = task.status == 'claimed' && task.claimed_at && task.claimed_by_id
        key = VolunteerClaimReview.token(task) if current
        receipts.each do |receipt|
          next if receipt['closed'] || receipt['key'] == key
          finish(task, receipt, owned)
          save(task, receipts, owned)
        end
        next unless deliver && current && task.claimed_at < now - 5.hours

        member = task.claimed_by
        next if !member || member.direct_notifications_suppressed?
        link = SlackUser.where(member_id: member.id, invalidated_at: nil).first
        next if link&.slack_id.blank?

        mode = connector.message_destination_mode
        receipt = receipts.find { |row| row['key'] == key && row['mode'] == mode && !row['closed'] }
        if receipt && receipt['slack_id'] != link.slack_id
          receipt['closed'] = true
          receipt = nil
        end
        unless receipt
          receipt = { 'key' => key, 'member_id' => member.id.to_s, 'claimed_at' => task.claimed_at,
            'slack_id' => link.slack_id, 'mode' => mode,
            'post_id' => SecureRandom.uuid, 'closed' => false }
          receipts << receipt
          save(task, receipts, owned)
        end
        minutes = ((now - task.claimed_at) / 60).floor
        hours, minutes = minutes.divmod(60)
        text = "You claimed *#{VolunteerClaimReview.escape(task.title)}* (#{task.display_number}) " \
          "#{hours}h #{minutes}m ago. When finished, use `/volunteer done #{task.task_number}`. " \
          "To release it, use `/volunteer release #{task.task_number} <reason>`."
        owned.call
        if receipt['ts']
          begin
            connector.update_slack_message(receipt['channel'], receipt['ts'], text, resolved_channel: true)
          rescue Slack::Web::Api::Errors::SlackError => error
            raise unless error.message == 'message_not_found'
            receipt.delete('ts')
            receipt['post_id'] = SecureRandom.uuid
            save(task, receipts, owned)
          end
        end
        unless receipt['ts']
          owned.call
          response = connector.send_slack_message(text, link.slack_id, client_msg_id: receipt['post_id'])
          raise 'Slack did not return a claimant DM receipt' unless response && response['ts'].present? && response['channel'].present?
          receipt.merge!('ts' => response['ts'], 'channel' => response['channel'])
          save(task, receipts, owned)
        end
        # Submission or release can race either chat.postMessage or chat.update.
        if VolunteerClaimReview.token(task.reload) != key
          finish(task, receipt, owned)
          save(task, receipts, owned)
        end
      end
    rescue SlackDeliveryLease::Busy
      nil
    rescue => error
      Service::ErrorReporter.notify(error)
    end

    private

    def with_delivery_lease(task, &block)
      SlackDeliveryLease.with("volunteer:claimant-dm:#{task.id}", &block)
    end

    def finalize_before_destruction!(task, owned)
      task.reload
      # Withdraw the claim so a failed Slack edit stays eligible for the daily
      # closure retry instead of refreshing the member's done/release commands.
      if task.status == 'claimed'
        owned.call
        VolunteerTask.where(id: task.id, status: 'claimed').update_all(status: 'cancelled')
        task.reload
      end
      receipts = task.claimant_reminders.deep_dup
      receipts.each do |receipt|
        next if receipt['closed']
        finish(task, receipt, owned)
        if receipt['ts'].present? && !receipt['closed']
          raise 'Claimant reminder belongs to a different Slack destination mode'
        end
        save(task, receipts, owned)
      end
    rescue StandardError => error
      destruction_unavailable!(error)
    end

    def destruction_unavailable!(error)
      Service::ErrorReporter.notify(error)
      raise ::Error::ServiceUnavailable.new(
        'Cannot delete task until its Slack reminders have been finalized; retry deletion after delivery recovers'
      )
    end

    def connector = Service::SlackConnector

    def save(task, receipts, owned)
      owned.call
      task.set(claimant_reminders: receipts.deep_dup)
    end

    def finish(task, receipt, owned)
      return unless receipt['mode'] == connector.message_destination_mode
      owned.call
      if receipt['ts']
        connector.update_slack_message(receipt['channel'], receipt['ts'], final_text(task, receipt), resolved_channel: true)
      end
      receipt['closed'] = true
    rescue Slack::Web::Api::Errors::SlackError => error
      raise unless error.message == 'message_not_found'
      receipt['closed'] = true
    end

    def final_text(task, receipt)
      # Erase the obsolete commands without disclosing task details to a former Slack identity.
      return 'This volunteer claim is closed.' unless SlackUser.where(member_id: receipt['member_id'], slack_id: receipt['slack_id']).exists?

      outcome = if task.claimed_by_id.to_s == receipt['member_id'] && task.claimed_at == receipt['claimed_at'] && task.completed_at
        'Submitted for review.'
      elsif task.status == 'cancelled'
        'Cancelled.'
      elsif task.status == 'available' || (task.status == 'denied' && !task.completed_at)
        'Released.'
      else
        'Claim closed.'
      end
      "*#{VolunteerClaimReview.escape(task.title)}* (#{task.display_number}): #{outcome}"
    end
  end
end
