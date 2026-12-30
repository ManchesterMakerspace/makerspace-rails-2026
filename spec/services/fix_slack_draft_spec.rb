require 'rails_helper'

RSpec.describe FixSlackDraft do
  let(:author) { create(:member, :current) }
  let(:team) { 'T123' }
  let(:ts) { "123.#{SecureRandom.random_number(10**9)}" }
  let(:key) { Digest::SHA256.hexdigest("#{team}/CSOURCE/#{ts}") }
  let(:client) { double('Slack') }
  let(:link) { 'https://space.slack.com/files/UAUTHOR/F3/manual.pdf' }
  let(:share) do
    { 'channel_id' => 'CSOURCE', 'ts' => ts, 'author_id' => 'UAUTHOR', 'text' => 'Preview',
      'files' => [
        { 'id' => 'F1', 'name' => 'Guard.jpg', 'mimetype' => 'image/jpeg' },
        { 'id' => 'F2', 'name' => 'Belt.png', 'mimetype' => 'image/png' },
        { 'id' => 'F3', 'name' => 'manual.pdf', 'permalink' => link, 'url_private' => 'download-token' },
        { 'id' => 'F4', 'name' => 'not-safe.pdf', 'permalink' => 'https://files.slack.com/files-pri/F4/download' }
      ] }
  end
  let(:original) { { 'ts' => ts, 'user' => 'UAUTHOR', 'text' => 'The belt is broken.' } }
  let(:identity) { { 'team' => { 'id' => team }, 'user' => { 'id' => 'UAUTHOR' } } }

  before do
    allow(Service::MemberProvisioning).to receive(:invite_slack)
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_TEAM_ID').and_return(team)
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('production')
    allow(Service::SlackConnector).to receive(:client).and_return(client)
    allow(client).to receive(:conversations_history).and_return('messages' => [original])
    allow(Service::SlackConnector).to receive(:send_slack_message) do |_, _, **options|
      @buttons = options[:blocks].last[:elements].map(&:deep_stringify_keys)
    end
    allow(Service::SlackConnector).to receive(:open_modal) { |_, view| @view = view }
    SlackUser.create!(member: author, slack_id: 'UAUTHOR')
  end

  after { REDIS.del("fix_slack_draft/#{key}") }

  def click(button: 0, user: 'UAUTHOR')
    FixSlack.interaction(identity.merge('type' => 'block_actions', 'user' => { 'id' => user }, 'trigger_id' => 'trigger',
      'actions' => [@buttons.fetch(button)], 'channel' => { 'id' => 'DDM' }, 'message' => { 'ts' => '4.001' }))
    @view
  end

  def submit(photos: [], files: [], links: [], acknowledged: false, category: 'broken', show: 'default')
    values = {
      title: { title: { value: 'Broken belt' } }, description: { description: { value: 'Edited description' } },
      category: { category: { selected_option: { value: category } } },
      show_identity: { show_identity: { selected_option: { value: show } } },
      photos: { photos: { type: 'file_input', files: files.map { |id| { id: id } } } },
      original_photos: { original_photos: { selected_options: photos.map { |id| { value: id } } } },
      file_links: { file_links: { selected_options: links.map { |id| { value: id } } } },
      link_privacy: { link_privacy: { selected_options: acknowledged ? [{ value: 'acknowledged' }] : [] } }
    }
    FixSlack.interaction(identity.merge('type' => 'view_submission', 'view' => {
      'callback_id' => 'fix_forward', 'private_metadata' => @view[:private_metadata], 'state' => { 'values' => values.deep_stringify_keys }
    }))
  end

  it 'privately invites the verified author once per original and offers removable photos, never raw URLs' do
    2.times { described_class.invite(team, share) }
    expect(client).to have_received(:conversations_history).once.with(channel: 'CSOURCE', latest: ts, inclusive: true, limit: 1)
    expect(Service::SlackConnector).to have_received(:send_slack_message).once.with(described_class::PROMPT, 'UAUTHOR', any_args)
    expect(@buttons.map { |button| button.dig('text', 'text') }).to eq(['Review ticket', 'Dismiss'])
    expect(@buttons.to_json).not_to include('broken', 'UAUTHOR', 'manual.pdf')
    expect(REDIS.get("fix_slack_draft/#{key}")).not_to include('broken', 'manual.pdf')
    view = click
    fields = view[:blocks].index_by { |block| block[:block_id] }
    expect(fields['description'][:element][:initial_value]).to eq(original['text'])
    expect(fields['original_photos'][:element][:initial_options].pluck(:value)).to eq(%w[F1 F2])
    expect(fields['file_links'][:element]).not_to have_key(:initial_options)
    expect(fields['link_privacy'][:element]).not_to have_key(:initial_options)
    expect(view.to_json).not_to include('download-token', 'not-safe.pdf', link)
    expect(FixTicket.count).to eq(0)
  end

  it 'uses partial preview content without borrowing text from another message and flags truncation' do
    allow(client).to receive(:conversations_history).and_return('messages' => [original.merge('ts' => '1.000', 'user' => 'UOTHER')])
    described_class.invite(team, share.merge('text' => 'x' * 3001))
    view = click
    description = view[:blocks].find { |block| block[:block_id] == 'description' }
    expect(description[:element][:initial_value]).to eq('x' * 3000)
    expect(view.to_json).to include('3,000', 'omitted text')
  end

  it 'merges partial file metadata and keeps unselected file links out of editable text' do
    original['files'] = [{ 'id' => 'F1' }, { 'id' => 'F3' }]
    original['text'] = "Read <#{link}|the manual> and check the belt"
    described_class.invite(team, share)
    view = click
    fields = view[:blocks].index_by { |block| block[:block_id] }
    expect(fields['original_photos'][:element][:initial_options].pluck(:value)).to eq(%w[F1 F2])
    expect(fields['file_links'][:element][:options].pluck(:value)).to eq(['F3'])
    expect(view.to_json).not_to include(link)
  end

  it 'recovers partial file details without downloading anything before review' do
    allow(ToolPhotoFile).to receive(:verify).with('F5').and_return('name' => 'bearing.png', 'mimetype' => 'image/png')
    allow(ToolPhotoFile).to receive(:verify).with('F6').and_raise(ToolPhotoFile::Missing)
    expect(ToolPhotoFile).not_to receive(:import)
    described_class.invite(team, share.merge('files' => [{ 'id' => 'F5' }, { 'id' => 'F6' }]))
    expect(click.to_json).to include('bearing.png', 'omitted text')
  end

  it 'still invites from a Slack author ID when the bot cannot read the original' do
    allow(client).to receive(:conversations_history).and_raise(Timeout::Error)
    described_class.invite(team, share)
    expect(click.to_json).to include('Preview', 'omitted text')
  end

  it 'ignores conflicts, bot sources, typed names and members over their limit' do
    described_class.invite(team, share.merge('author_id' => 'UOTHER'))
    allow(client).to receive(:conversations_history).and_return('messages' => [original.merge('bot_id' => 'B1')])
    described_class.invite(team, share)
    allow(client).to receive(:conversations_history).and_return('messages' => [])
    described_class.invite(team, share.except('author_id').merge('author_name' => 'UAUTHOR'))
    allow(FixTicketService).to receive(:capacity!).and_raise(Error::UnprocessableEntity.new)
    described_class.invite(team, share)
    expect(Service::SlackConnector).not_to have_received(:send_slack_message)
  end

  it 'rejects another member, tampering, loss of the original link and expiration' do
    SlackUser.create!(member: create(:member, :current), slack_id: 'UOTHER')
    described_class.invite(team, share)
    expect(click(user: 'UOTHER')[:callback_id]).to eq('fix_error')
    value = @buttons.first['value']
    @buttons.first['value'] = { token: 'invalid' }.to_json
    expect(click[:callback_id]).to eq('fix_error')
    @buttons.first['value'] = value
    expect(click[:callback_id]).to eq('fix_forward')
    travel 25.hours do
      expect(submit[:response_action]).to eq('errors')
      expect(click[:callback_id]).to eq('fix_error')
    end
    # SlackUser fields are read-only through a loaded document. Mirror the
    # collection-level invalidation used by the identity sync.
    SlackUser.collection.find(slack_id: 'UAUTHOR').update_one('$set' => { invalidated_at: Time.current })
    expect(SlackUser.where(slack_id: 'UAUTHOR').exists?).to be(false)
    expect(click[:callback_id]).to eq('fix_error')
    expect(FixTicket.count).to eq(0)
  end

  it 'dismisses only the private invitation and invalidates a previously opened draft' do
    described_class.invite(team, share)
    click
    expect(Service::SlackConnector).to receive(:update_slack_message).with('DDM', '4.001', anything, resolved_channel: true, blocks: [])
    click(button: 1)
    expect(submit[:response_action]).to eq('errors')
    expect(click[:callback_id]).to eq('fix_error')
  end

  it 'rechecks capacity before showing any private content' do
    described_class.invite(team, share)
    allow(FixTicketService).to receive(:capacity!).and_raise(Error::UnprocessableEntity.new('At limit'))
    expect(click[:callback_id]).to eq('fix_error')
    expect(@view.to_json).not_to include(original['text'], 'manual.pdf')
  end

  it 'enforces combined photo limits, trusted selections and explicit consent when anonymous' do
    described_class.invite(team, share)
    click
    expect(FixTicketService).not_to receive(:create!)
    expect(submit(photos: %w[F1 F2], files: %w[F5 F6])[:errors]).to have_key('photos')
    expect(submit(photos: ['FUNKNOWN'])[:response_action]).to eq('errors')
    expect(submit(links: ['F4'], acknowledged: true)[:response_action]).to eq('errors')
    expect(submit(links: ['F3'])[:errors]).to have_key('link_privacy')
    expect(submit(links: ['F3'], category: 'donation_offer', show: 'false')[:errors]).to have_key('link_privacy')
  end

  it 'submits only approved file pages and chosen originals plus replacements once' do
    described_class.invite(team, share)
    click
    ticket = create(:fix_ticket, reporter_id: author.id)
    allow(ShortUrl).to receive(:base_url).and_return('https://portal.example.com')
    expect(FixTicketService).to receive(:create!).once.with(actor: author,
      attributes: hash_including('description' => 'Edited description', 'submission_key' => key),
      slack_files: %w[F2 F5 F6], slack_source: key,
      file_links: [{ 'url' => link, 'label' => 'manual.pdf' }]).and_return(ticket)
    results = 2.times.map do
      submit(photos: ['F2'], files: %w[F5 F6], links: ['F3'], acknowledged: true)[:response_action]
    end
    expect(results).to eq(%w[update errors])
  end

  it 'allows a named donation offer to select a link without the anonymous confirmation' do
    described_class.invite(team, share)
    click
    ticket = create(:fix_ticket, reporter_id: author.id)
    allow(ShortUrl).to receive(:base_url).and_return('https://portal.example.com')
    expect(FixTicketService).to receive(:create!).with(actor: author, attributes: hash_including('category' => 'donation_offer'),
      file_links: [{ 'url' => link, 'label' => 'manual.pdf' }]).and_return(ticket)
    expect(submit(links: ['F3'], category: 'donation_offer')[:response_action]).to eq('update')
  end
end
