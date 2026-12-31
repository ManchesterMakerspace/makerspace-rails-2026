require 'rails_helper'

RSpec.describe Service::FixTicketSlackCanvas do
  let(:slack) { Service::SlackConnector }
  let(:channel) { 'C1234567890' }
  let(:rm) { 'C9876543210' }
  let(:reporter) { create(:member, :current) }
  let(:key) { "fix_ticket_canvas/TWORK/#{channel}" }
  let(:ticket) { create(:fix_ticket, reporter_id: reporter.id) }

  before do
    SystemConfig.set('slack_channel_tickets', channel)
    SystemConfig.set('slack_channel_rm', rm)
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('production')
    allow(slack).to receive(:team_id).and_return('TWORK')
    allow(slack).to receive(:create_canvas).and_return('FOPEN')
    allow(slack).to receive(:set_canvas_channel_access)
    allow(slack).to receive(:replace_canvas)
    allow(slack).to receive(:lookup_canvas_sections).and_return([])
    allow(slack).to receive(:edit_canvas)
    allow(ShortUrl).to receive(:base_url).and_return('https://portal.example.com')
  end

  def existing
    SystemConfig.set(key, 'FOPEN').update!(last_run_status: 'success')
  end

  it 'attaches one tab with every active ticket newest first, including private tickets without identities or notes' do
    shop = create(:shop, name: 'Wood Shop')
    tool = create(:tool, shop: shop, name: 'Drill Press')
    now = Time.utc(2026, 7, 16, 19, 15)
    old = create(:fix_ticket, reporter_id: reporter.id, title: 'Guard loose', shop_id: shop.id, tool_id: tool.id,
      description: "Needs work\n\n<@U123> [bad](https://example.com) Ticket #1 —",
      status: 'waiting_for_parts', created_at: now - 1.day, updated_at: now)
    FixTicketEvent.create!(ticket_id: old.id, kind: 'note', revision: 1, note: 'confidential note')
    create(:fix_ticket, reporter_id: reporter.id, title: 'Clamp', status: 'in_progress', uncatalogued_tool: 'Vise',
      show_identity: true, created_at: now - 1.hour)
    latest = create(:fix_ticket, reporter_id: reporter.id, title: 'Ceiling', category: 'other',
      description: 'Dripping water', created_at: now)
    %w[resolved rejected withdrawn].each do |state|
      create(:fix_ticket, title: "Closed #{state}", status: state, reporter_id: reporter.id)
    end

    expect(slack).to receive(:create_canvas).with('Open Tickets', channel_id: channel).once.and_return('FOPEN')
    expect(slack).to receive(:set_canvas_channel_access).with('FOPEN', channel)
    expect(slack).to receive(:replace_canvas) do |canvas, body|
      expect(canvas).to eq('FOPEN')
      expect(body.scan(/\*\*Ticket #/).length).to eq(3)
      expect(body.index('[Ceiling]')).to be < body.index('[Clamp]')
      expect(body.index('[Clamp]')).to be < body.index('[Guard loose]')
      expect(body).to include("[Ceiling](https://portal.example.com/fix-tickets/#{latest.id})",
        'Shop · Wood Shop', 'Tool · Drill Press', 'Tool · Vise', 'No shop', 'No tool',
        'Waiting for parts', 'In progress', 'Created 2026-07-15 15:15 EDT',
        "Updated 2026-07-16 15:15 EDT  \n**Broken** — Needs work", "**Other** — Dripping water")
      expect(body).not_to include('Closed', reporter.fullname, reporter.id.to_s, 'confidential note', '<@U123>', '[bad](')
    end
    described_class.rebuild!
    expect(SystemConfig.get(key)).to eq('FOPEN')
  end

  it 'inserts at the start, updates in place on retry, and removes closed tickets using the exact marker' do
    existing
    marker = "Ticket ##{ticket.id} —"
    expect(slack).to receive(:lookup_canvas_sections).with('FOPEN', contains_text: marker).exactly(5).times
      .and_return([], [{ 'id' => 'A' }], [Struct.new(:section_id).new('B')], [], [])
    expect(slack).to receive(:edit_canvas).with('FOPEN', [hash_including(operation: 'insert_at_start',
      document_content: hash_including(markdown: include('[Drill]')))]).ordered
    described_class.sync!(ticket.id.to_s)
    ticket.update!(title: 'Updated drill', description: 'New description')
    expect(slack).to receive(:edit_canvas).with('FOPEN', [hash_including(operation: 'replace', section_id: 'A',
      document_content: hash_including(markdown: include('[Updated drill]', 'New description')))]).ordered
    described_class.sync!(ticket.id)
    ticket.update!(status: 'resolved')
    expect(slack).to receive(:edit_canvas).with('FOPEN', [{ operation: 'delete', section_id: 'B' }]).ordered
    2.times { described_class.sync!(ticket.id) }
    ticket.update!(status: 'open')
    expect(slack).to receive(:edit_canvas).with('FOPEN', [hash_including(operation: 'insert_at_start')]).ordered
    described_class.sync!(ticket.id)
    expect(slack).not_to have_received(:replace_canvas)
  end

  it 'uses the resolved channels and skips shared, disabled and redirected destinations' do
    SystemConfig.set('slack_channel_tickets', '#fix')
    allow(slack).to receive(:find_channel_id).with('#fix').and_return(rm)
    described_class.rebuild!
    SystemConfig.set('slack_channel_tickets', '')
    described_class.rebuild!
    SystemConfig.set('slack_channel_tickets', channel)
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('test')
    described_class.sync!(ticket.id)
    expect(slack).not_to have_received(:create_canvas)
    expect(slack).not_to have_received(:replace_canvas)
  end

  it 'fails closed if the RM destination cannot be resolved' do
    SystemConfig.set('slack_channel_rm', '#unavailable')
    allow(slack).to receive(:find_channel_id).and_return(nil)
    expect { described_class.rebuild! }.to raise_error(/verify distinct/)
    expect(slack).not_to have_received(:create_canvas)
  end

  it 'splits long rebuilds between tickets and appends the remaining entries in order' do
    existing
    stub_const('Service::FixTicketSlackCanvas::MAX_CONTENT_BYTES', 450)
    3.times do |i|
      create(:fix_ticket, title: "Part #{i}", description: 'Repair ' * 15, reporter_id: reporter.id,
        created_at: i.days.ago)
    end
    documents = []
    expect(slack).to receive(:replace_canvas).with('FOPEN', anything).ordered { |_, body| documents << body }
    expect(slack).to receive(:edit_canvas).twice.ordered do |canvas, changes|
      expect(canvas).to eq('FOPEN')
      expect(changes).to match([hash_including(operation: 'insert_at_end')])
      documents << changes.first.dig(:document_content, :markdown)
    end
    described_class.rebuild!
    documents.each_with_index do |doc, i|
      expect(doc.bytesize).to be <= described_class::MAX_CONTENT_BYTES
      expect(doc).to include("[Part #{i}]", '**Broken** — Repair')
    end
    expect(documents.last).to end_with(described_class::FOOTER)
  end

  it 'never redirects a previously allocated tab to another channel' do
    existing
    SystemConfig.set('slack_channel_tickets', 'G2222222222')
    expect(slack).to receive(:create_canvas).with('Open Tickets', channel_id: 'G2222222222').and_return('FOTHER')
    described_class.sync!(ticket.id)
    expect(slack).to have_received(:replace_canvas).with('FOTHER', include('[Drill]'))
    expect(slack).not_to have_received(:edit_canvas)
  end

  it 'rebuilds from current data on ambiguous lookup instead of editing an unrelated section' do
    existing
    allow(slack).to receive(:lookup_canvas_sections).and_return([{ id: 'A' }, { id: 'B' }])
    described_class.sync!(ticket.id)
    expect(slack).not_to have_received(:edit_canvas)
    expect(slack).to have_received(:replace_canvas).with('FOPEN', include('[Drill]'))
  end

  it 'recreates a deleted canvas and fully populates it even for the first incremental sync' do
    existing
    allow(slack).to receive(:lookup_canvas_sections).and_raise(Slack::Web::Api::Errors::CanvasDeleted.new('canvas_deleted'))
    allow(slack).to receive(:create_canvas).and_return('FNEW')
    described_class.sync!(ticket.id.to_s)
    expect(slack).to have_received(:replace_canvas).with('FNEW', include('[Drill]'))
    expect(SystemConfig.get(key)).to eq('FNEW')
  end

  it 'reuses a pending allocation if an initial build fails and handles an empty list' do
    expect(slack).to receive(:replace_canvas).once.ordered.and_raise('temporary error')
    expect { described_class.rebuild! }.to raise_error('temporary error')
    expect(slack).to receive(:replace_canvas).with('FOPEN', described_class::FOOTER).once.ordered
    described_class.sync!('123')
    expect(slack).to have_received(:create_canvas).once
    expect(slack).not_to have_received(:lookup_canvas_sections)
  end
end
