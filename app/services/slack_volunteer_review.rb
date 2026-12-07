class SlackVolunteerReview
  CALLBACK = 'volunteer_claim_decision'

  def self.interact(payload)
    new(payload).call
  end

  def initialize(payload)
    @payload = payload
    @user = payload.dig('user', 'id')
    @submission = payload['type'] == 'view_submission'
  end

  def call
    link = SlackUser.where(slack_id: @user, invalidated_at: nil).first if @user.present?
    actor = Member.where(id: link.member_id).first if link&.member_id
    raise Error::Forbidden.new('Link your member account before reviewing claims.') unless actor
    if @submission
      metadata = verifier.verified(@payload.dig('view', 'private_metadata'), purpose: CALLBACK)
      unless metadata && metadata['user'] == @user && metadata['actor'] == actor.id.to_s
        raise Error::Forbidden.new('This review has expired or your account changed.')
      end
      token = metadata.fetch('claim')
    else
      action = Array(@payload['actions']).find { |item| item['action_id'] == 'volunteer_review_open' }
      token = action&.fetch('value', '').to_s
    end
    id = token.partition('|').first
    task = VolunteerTask.where(id: id).first if BSON::ObjectId.legal?(id)
    unless task && task.status == 'pending' && VolunteerClaimReview.token(task) == token
      raise Error::UnprocessableEntity.new('This submission is no longer awaiting review.')
    end
    unless actor.id != task.claimed_by_id && VolunteerClaimReview.authorized?(actor, task)
      raise Error::Forbidden.new('You cannot review this submission.')
    end

    if @submission
      fields = @payload.dig('view', 'state', 'values') || {}
      decision = fields.dig('decision', 'choice', 'selected_option', 'value')
      reason = fields.dig('reason', 'text', 'value').to_s.strip
      if %w[release reject].include?(decision) && reason.blank?
        return { response_action: 'errors', errors: { reason: 'Enter a reason for this action.' } }
      end
      VolunteerClaimReview.decide!(task, actor, decision, reason: reason, expected: token, channel: metadata['channel']) do
        raise Error::Forbidden.new('Your Slack account link changed.') unless SlackUser.where(slack_id: @user, member_id: actor.id).exists?
      end
      { response_action: 'update', view: alert('Claim review saved.') }
    else
      channel = @payload.dig('channel', 'id')
      metadata = verifier.generate({ 'actor' => actor.id.to_s, 'user' => @user, 'claim' => token,
        'channel' => channel }, purpose: CALLBACK, expires_in: 1.hour)
      visibility = VolunteerTaskVisibility.new(task, actor)
      lines = ["#{task.title.to_s.first(240)} (#{task.display_number})", task.description.to_s.first(1200),
        "Volunteer credit: #{task.credit_value}", "Claimant: #{task.claimed_by&.fullname || 'Unknown member'}",
        "Claimed: #{task.claimed_at&.in_time_zone}", "Submitted: #{task.completed_at&.in_time_zone}"]
      lines << "Shop: #{visibility.shop.name}" if visibility.shop
      tools = visibility.prerequisite_tools.map(&:name)
      lines << "Prerequisite tools: #{tools.join(', ')}" if tools.any?
      view = { type: 'modal', callback_id: CALLBACK, private_metadata: metadata, title: plain('Review volunteer claim'),
        submit: plain('Save decision'), close: plain('Cancel'), blocks: [
          { type: 'section', text: plain(lines.compact.join("\n").first(2950)) },
          { type: 'input', block_id: 'decision', label: plain('Decision'), element: {
            type: 'radio_buttons', action_id: 'choice', options: %w[verify release reject].map { |op| { text: plain(op.capitalize), value: op } } } },
          { type: 'input', block_id: 'reason', optional: true, label: plain('Reason (required for release or rejection)'),
            element: { type: 'plain_text_input', action_id: 'text', multiline: true } }
        ] }
      Service::SlackConnector.open_modal(@payload['trigger_id'], view)
      {}
    end
  rescue Error::CustomError => error
    return { response_action: 'update', view: alert(error.message) } if @submission
    Service::SlackConnector.open_modal(@payload['trigger_id'], alert(error.message))
    {}
  end

  private

  def verifier = Rails.application.message_verifier(CALLBACK)
  def plain(text) = { type: 'plain_text', text: text }

  def alert(text)
    { type: 'modal', callback_id: 'volunteer_review_result', title: plain('Volunteer claim'), close: plain('Close'),
      blocks: [{ type: 'section', text: plain(text) }] }
  end
end
