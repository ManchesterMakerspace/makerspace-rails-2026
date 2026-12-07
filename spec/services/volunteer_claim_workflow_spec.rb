require 'rails_helper'

RSpec.describe 'Volunteer claim reminders and Slack reviews' do
  let(:member) { create(:member, :current) }
  let(:reviewer) { create(:member, :current) }
  let(:shop) { create(:shop) }
  let(:tools) { create_list(:tool, 2, shop: shop) }
  let(:connector) { Service::SlackConnector }
  let(:now) { Time.current.change(usec: 0) }
  let(:task) do
    VolunteerTask.create!(title: 'Clean the saws', description: 'Empty both dust bins', shop_id: shop.id,
      prerequisite_tool_ids: tools.map { |tool| tool.id.to_s }, created_by_id: reviewer.id,
      status: 'claimed', claimed_at: now - 5.hours, claimed_by_id: member.id)
  end

  before do
    SlackUser.create!(member: member, slack_id: 'UCLAIM')
    SlackUser.create!(member: reviewer, slack_id: 'UREVIEW')
    allow(connector).to receive(:send_slack_message).and_return({ 'channel' => 'DCLAIM', 'ts' => '100.01' })
    allow(connector).to receive(:update_slack_message)
    allow(Service::ErrorReporter).to receive(:notify)
    allow_any_instance_of(VolunteerTask).to receive(:enqueue_volunteer_canvas_sync)
    allow_any_instance_of(VolunteerTask).to receive(:notify_member_task_released)
    allow(ShortUrl).to receive(:base_url).and_return('https://portal.example.org')
  end

  def assign(member, ids)
    CheckoutApprover.create!(member: member, tool_ids: ids.map { |tool| tool.id.to_s })
  end

  it 'waits strictly more than five hours, updates the same DM, and closes it when submitted' do
    task
    travel_to(now) { VolunteerEventReminderJob.perform_now }
    expect(connector).not_to have_received(:send_slack_message)
    travel_to(now + 1.minute) { VolunteerEventReminderJob.perform_now }
    travel_to(now + 2.hours) { VolunteerEventReminderJob.perform_now }
    expect(connector).to have_received(:send_slack_message).with(a_string_including(task.title, task.display_number,
      '5h 1m ago', "/volunteer done #{task.task_number}", "/volunteer release #{task.task_number} <reason>"), 'UCLAIM',
      client_msg_id: kind_of(String)).once
    expect(connector).to have_received(:update_slack_message).with('DCLAIM', '100.01', a_string_including('7h 0m ago'), resolved_channel: true)
    expect(task.reload.claimant_reminders.first).to include('ts' => '100.01', 'closed' => false)
    VolunteerClaimReview.submit!(task, member)
    expect(connector).to have_received(:update_slack_message).with('DCLAIM', '100.01', a_string_including('Submitted for review'), resolved_channel: true)
    expect(task.reload.claimant_reminders.first['closed']).to be true
    expect(connector).to have_received(:send_slack_message).with(a_string_including('awaiting verification'), anything,
      blocks: array_including(hash_including(type: 'actions')))
  end

  it 'retires the existing claimant DM before deleting its task' do
    VolunteerClaimReminder.run(task, now + 1.minute)
    expect(connector).to receive(:update_slack_message).with('DCLAIM', '100.01',
      "*#{task.title}* (#{task.display_number}): Cancelled.", resolved_channel: true) do
      expect(VolunteerTask.find(task.id).claimant_reminders.sole['closed']).to be false
    end
    task.destroy!
    expect(VolunteerTask.where(id: task.id)).not_to exist
    expect(connector).to have_received(:send_slack_message).once
  end

  it 'clears instructions without disclosing task details after the claimant unlinks Slack' do
    VolunteerClaimReminder.run(task, now + 1.minute)
    SlackUser.where(member_id: member.id).delete_all
    task.destroy!
    expect(connector).to have_received(:update_slack_message).with('DCLAIM', '100.01',
      'This volunteer claim is closed.', resolved_channel: true).once
  end

  it 'retains a posted receipt until deletion can edit the original Slack destination' do
    allow(connector).to receive(:message_destination_mode).and_return('production')
    VolunteerClaimReminder.run(task, now + 1.minute)
    allow(connector).to receive(:message_destination_mode).and_return('test')
    expect { task.destroy! }.to raise_error(Error::ServiceUnavailable)
    expect(task.reload.claimant_reminders.sole).to include('ts' => '100.01', 'closed' => false)
    expect(connector).not_to have_received(:update_slack_message)
    allow(connector).to receive(:message_destination_mode).and_return('production')
    task.destroy!
    expect(connector).to have_received(:update_slack_message).once
  end

  it 'preserves the receipt on Slack failure and lets the daily job close it before deletion is retried' do
    VolunteerClaimReminder.run(task, now + 1.minute)
    allow(connector).to receive(:update_slack_message).and_raise(IOError, 'Slack unavailable')
    expect { task.destroy! }.to raise_error(Error::ServiceUnavailable)
    expect(task.reload.status).to eq('cancelled')
    expect(task.claimant_reminders.sole).to include('channel' => 'DCLAIM', 'ts' => '100.01', 'closed' => false)

    allow(connector).to receive(:update_slack_message).and_return('ok' => true)
    VolunteerEventReminderJob.perform_now
    expect(task.reload.claimant_reminders.sole['closed']).to be true
    expect(connector).not_to receive(:update_slack_message)
    task.destroy!
    expect(VolunteerTask.where(id: task.id)).not_to exist
  end

  it 'defers deletion during claimant delivery and accepts an already deleted Slack DM on retry' do
    VolunteerClaimReminder.run(task, now + 1.minute)
    SlackDeliveryLease.with("volunteer:claimant-dm:#{task.id}") do
      expect { task.destroy! }.to raise_error(Error::ServiceUnavailable)
      expect(VolunteerTask.find(task.id).claimant_reminders.sole['closed']).to be false
    end
    allow(connector).to receive(:update_slack_message).and_raise(Slack::Web::Api::Errors::SlackError, 'message_not_found')
    task.destroy!
    expect(VolunteerTask.where(id: task.id)).not_to exist
    expect(connector).to have_received(:send_slack_message).once
  end

  it 'keeps a receipt through a transient error and replaces a confirmed deleted DM' do
    VolunteerClaimReminder.run(task, now + 1.hour)
    allow(connector).to receive(:update_slack_message).and_raise(IOError, 'Temporary failure')
    VolunteerClaimReminder.run(task, now + 2.hours)
    expect(connector).to have_received(:send_slack_message).once
    allow(connector).to receive(:update_slack_message).and_raise(Slack::Web::Api::Errors::SlackError, 'message_not_found')
    allow(connector).to receive(:send_slack_message).and_return({ 'channel' => 'DCLAIM', 'ts' => '101.01' })
    VolunteerClaimReminder.run(task, now + 3.hours)
    expect(task.reload.claimant_reminders.sole['ts']).to eq('101.01')
    expect(connector).to have_received(:send_slack_message).twice
  end

  it 'allows the claimant to release their own unfinished work and keeps the reason off the channel' do
    job = SlackVolunteerJob.new
    allow(job).to receive(:post_response)
    command = { 'user_id' => 'UREVIEW', 'channel_id' => 'CORIGIN', 'text' => "release #{task.task_number} private reason" }
    job.perform(command)
    expect(task.reload.status).to eq('claimed')
    job.perform(command.merge('user_id' => 'UCLAIM'))
    expect(task.reload.attributes).to include('status' => 'available', 'rejection_reason' => 'private reason')
    expect(connector).to have_received(:send_slack_message).with(a_string_including('free to claim', task.display_number), 'CORIGIN').once
    expect(connector).not_to have_received(:send_slack_message).with(a_string_including('private reason'), 'CORIGIN')
  end

  it 'includes only checkout reviewers covering every prerequisite, once across grants and daily retries' do
    task.update!(status: 'pending', completed_at: now)
    partial = create(:member, :current)
    SlackUser.create!(member: partial, slack_id: 'UPARTIAL')
    assign(partial, [tools.first])
    assign(reviewer, tools)
    manager = create(:member, :current, :resource_manager, resource_manager_shop_ids: [shop.id.to_s])
    SlackUser.create!(member: manager, slack_id: 'UBOTH')
    CheckoutApprover.create!(member: manager, shop_ids: [shop.id.to_s])
    2.times { VolunteerApproverNotification.notify!(task) }
    %w[UREVIEW UBOTH].each do |recipient|
      expect(connector).to have_received(:send_slack_message).with(anything, recipient, blocks: kind_of(Array)).once
    end
    expect(connector).not_to have_received(:send_slack_message).with(anything, 'UPARTIAL', any_args)
    expect(task.reload.approver_notifications.values.sole.keys).to contain_exactly(manager.id.to_s, reviewer.id.to_s)
    reviewer.set(member_contract_signed_date: nil)
    expect(VolunteerClaimReview.authorized?(reviewer, task)).to be false
  end

  it 'routes reminders to the current linked identity after a claimant relinks' do
    VolunteerClaimReminder.run(task, now + 1.minute)
    SlackUser.where(slack_id: 'UCLAIM').delete_all
    SlackUser.create!(member: member, slack_id: 'UNEW')
    VolunteerClaimReminder.run(task, now + 1.day)
    expect(connector).to have_received(:send_slack_message).with(anything, 'UNEW', client_msg_id: kind_of(String)).once
    expect(connector).not_to have_received(:update_slack_message)
    expect(task.reload.claimant_reminders.map { |row| row.values_at('slack_id', 'closed') })
      .to eq([['UCLAIM', true], ['UNEW', false]])
  end

  it 'only clears the cooldown owned by the released recurring claim', requires_transactions: true do
    parent = VolunteerTask.create!(title: 'Weekly sweep', description: 'Sweep benches', status: 'recurring',
      days: 7, next_available: Date.current + 7, claimed_at: now, created_by_id: reviewer.id)
    old = VolunteerTask.create!(title: parent.title, description: parent.description, status: 'claimed',
      parent_task_id: parent.id, claimed_at: now - 8.days, claimed_by_id: member.id, created_by_id: reviewer.id)
    recent = VolunteerTask.create!(title: parent.title, description: parent.description, status: 'claimed',
      parent_task_id: parent.id, claimed_at: now, claimed_by_id: member.id, created_by_id: reviewer.id)
    VolunteerClaimReview.decide!(old, member, 'release', reason: 'Unable to finish', allow_self_release: true)
    expect(parent.reload.next_available).to eq(Date.current + 7)
    VolunteerClaimReview.decide!(recent, member, 'release', reason: 'Work reassigned', allow_self_release: true)
    expect(parent.reload.next_available).to be_nil
    expect(recent.reload.status).to eq('denied')
  end

  it 'keeps a pending claim out of reach of its ordinary claimant' do
    task.update!(status: 'pending', completed_at: now)
    expect { VolunteerClaimReview.decide!(task, member, 'release', reason: 'Changed plans', allow_self_release: true) }
      .to raise_error(Error::Forbidden)
    expect(task.reload.status).to eq('pending')
  end

  it 'binds the modal to the actor and submission and rechecks tool authority when saving' do
    assignment = assign(reviewer, tools)
    task.update!(status: 'pending', completed_at: now)
    action = { 'type' => 'block_actions', 'user' => { 'id' => 'UREVIEW' }, 'channel' => { 'id' => 'CORIGIN' },
      'trigger_id' => 'trigger', 'actions' => [{ 'action_id' => 'volunteer_review_open', 'value' => VolunteerClaimReview.token(task.reload) }] }
    opened = nil
    allow(connector).to receive(:open_modal) { |_, view| opened = view }
    SlackVolunteerReview.interact(action)
    expect(opened[:blocks].first[:text][:text]).to include(task.title, task.description, member.fullname)
    submit = { 'type' => 'view_submission', 'user' => action['user'], 'view' => {
      'private_metadata' => opened[:private_metadata], 'state' => { 'values' => {
        'decision' => { 'choice' => { 'selected_option' => { 'value' => 'release' } } },
        'reason' => { 'text' => { 'value' => '' } } } } } }
    expect(SlackVolunteerReview.interact(submit)).to include(response_action: 'errors')
    submit['view']['state']['values']['reason']['text']['value'] = 'Unable to verify'
    assignment.update!(tool_ids: [tools.first.id.to_s])
    expect(SlackVolunteerReview.interact(submit).to_s).to include('cannot review')
    assignment.update!(tool_ids: tools.map { |tool| tool.id.to_s })
    expect(SlackVolunteerReview.interact(submit.merge('user' => { 'id' => 'UCLAIM' })).to_s).to include('account changed')
    expect(SlackVolunteerReview.interact(submit).to_s).to include('Claim review saved')
    expect(task.reload.status).to eq('available')
    expect(VolunteerCredit.where(task_id: task.id)).to be_empty
    expect(SlackVolunteerReview.interact(submit).to_s).to include('no longer awaiting')
  end
end
