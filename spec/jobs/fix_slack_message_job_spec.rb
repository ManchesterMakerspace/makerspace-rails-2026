require 'rails_helper'

RSpec.describe FixSlackMessageJob do
  let(:team) { 'T123' }
  let(:message) { { 'user' => 'UFORWARDER', 'ts' => '2.001', 'channel' => 'CFIX12345', 'text' => 'A comment' } }
  let(:share) { { 'is_share' => true, 'channel_id' => 'COTHER', 'ts' => '1.001', 'author_id' => 'UAUTHOR', 'text' => 'Broken' } }
  let(:forward) { message.merge('attachments' => [share]) }
  let(:reply) { message.merge('thread_ts' => '1.001', 'subtype' => 'file_share', 'files' => [{ 'id' => 'F1' }]) }

  before do
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_TEAM_ID').and_return(team)
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('production')
    allow(SystemConfig).to receive(:slack_tickets_channel).and_return('#fix')
    allow(Service::SlackConnector).to receive(:resource_managers_channel).and_return('CRM123456')
    allow(Service::SlackConnector).to receive(:find_channel_id).with('#fix').and_return('CFIX12345')
    allow(Service::SlackConnector).to receive(:find_channel_id).with('CRM123456').and_return('CRM123456')
    allow(FixSlackDraft).to receive(:invite)
    allow(FixTicketPhotos).to receive(:import_reply!)
  end

  def deliver(event)
    candidate = described_class.candidate(team, event)
    described_class.new.perform(team, candidate) if candidate
  end

  it 'accepts a top-level forward or delayed Slack preview, dropping the forwarder comment' do
    deliver(forward)
    expect(FixSlackDraft).to have_received(:invite).with(team, share.except('is_share').merge('files' => []))
    delayed = forward.merge('attachments' => [share.except('is_share').merge('is_msg_unfurl' => true)])
    deliver('channel' => message['channel'], 'subtype' => 'message_changed', 'message' => delayed)
    expect(FixSlackDraft).to have_received(:invite).twice
    expect(FixTicketPhotos).not_to have_received(:import_reply!)
  end

  it 'ignores other workspaces, typed URLs, ambiguous shares, bots, edited replies and threaded forwards' do
    expect(described_class.candidate('TOTHER', reply)).to be_nil
    [
      message.merge('text' => 'https://space.slack.com/archives/COTHER/p1001'),
      forward.merge('attachments' => [share, share]), forward.merge('bot_id' => 'B1'),
      forward.merge('team' => 'TOTHER'), forward.merge('attachments' => [share.merge('author_team_id' => 'TOTHER')]),
      reply.except('files'), reply.merge('bot_profile' => { 'id' => 'B1' }), reply.merge('app_id' => 'A1'),
      reply.merge('attachments' => [share]), reply.merge('subtype' => 'message_changed', 'message' => reply)
    ].each { |event| expect(described_class.candidate(team, event)).to be_nil }
  end

  it 'requires distinct resolved IDs and an actual DM destination for invitations' do
    deliver(forward.merge('channel' => 'CRM123456'))
    allow(Service::SlackConnector).to receive(:find_channel_id).with('CRM123456').and_return('CFIX12345', nil, 'CRM123456')
    2.times { deliver(forward) }
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('test')
    deliver(forward)
    expect(FixSlackDraft).not_to have_received(:invite)
  end

  it 'applies only the tickets-channel match to direct human photo replies' do
    allow(Service::SlackConnector).to receive(:find_channel_id).with('CRM123456').and_return('CFIX12345')
    deliver(reply)
    deliver(reply.merge('channel' => 'COTHER'))
    allow(Service::SlackConnector).to receive(:find_channel_id).with('#fix').and_return(nil)
    deliver(reply)
    deliver(forward)
    allow(SystemConfig).to receive(:slack_tickets_channel).and_return('')
    deliver(reply)
    deliver(forward)
    expect(FixTicketPhotos).to have_received(:import_reply!).once.with(team: team, message: reply.except('subtype'))
    expect(FixSlackDraft).not_to have_received(:invite)
  end
end
