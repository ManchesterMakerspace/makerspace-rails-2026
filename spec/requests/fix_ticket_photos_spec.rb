require 'rails_helper'

RSpec.describe 'Fix ticket photos', type: :request do
  let(:member) { create(:member, :current) }
  let(:viewer) { create(:member, :current) }
  let(:ticket) { create(:fix_ticket, reporter_id: member.id) }
  let(:path) { "/api/fix_tickets/#{ticket.id}" }
  let(:client) { double('Slack') }
  let(:failure_audits) { AuditLog.where(event_type: 'ticket_photo_upload_failed') }
  include_context 'authenticated ticket request'

  before do
    allow(Service::MemberProvisioning).to receive(:invite_slack)
    allow(ToolPhotoFile).to receive(:normalize).and_return('jpeg'.b)
    allow(ToolPhotoFile).to receive(:upload).and_return('FBOT')
    allow(ToolPhotoFile).to receive(:download).and_return('jpeg')
    allow(Service::SlackConnector).to receive(:client).and_return(client)
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_TEAM_ID').and_return('TTEST')
    allow(ENV).to receive(:[]).with('SLACK_ENV').and_return('production')
    allow(ShortUrl).to receive(:base_url).and_return('https://portal.example.com')
    SystemConfig.set('slack_channel_tickets', '')
  end

  def stage(id = SecureRandom.uuid)
    post '/api/fix_tickets/photos', params: { uploadId: id, imageBase64: 'image' }, as: :json
    expect(response).to have_http_status(:created), response.body
    response.parsed_body.fetch('photoId')
  end

  it 'stages once per member and rejects invalid or unauthenticated uploads' do
    key = SecureRandom.uuid
    expect(stage(key)).to eq(stage(key))
    sign_in viewer
    stage(key)
    expect(FixTicketPhotoUpload.count).to eq(2)
    allow(ToolPhotoFile).to receive(:normalize).and_raise(ToolPhotoFile::Invalid)
    post '/api/fix_tickets/photos', params: { upload_id: SecureRandom.uuid }, as: :json
    expect(response).to have_http_status(:unprocessable_entity)
    sign_out viewer
    post '/api/fix_tickets/photos', params: {}, as: :json
    expect(response).to have_http_status(:unauthorized)
  end

  it 'audits processing failures before a ticket exists without storing the request or member' do
    allow(ToolPhotoFile).to receive(:normalize).and_raise(ToolPhotoFile::Invalid.new(:too_large))
    post '/api/fix_tickets/photos', params: { uploadId: SecureRandom.uuid, imageBase64: 'private-image' }, as: :json
    expect(response).to have_http_status(:unprocessable_content)
    expect(response.parsed_body['failureReason']).to include('exceeds 10 MiB')
    log = failure_audits.sole
    expect(log.after_snapshot).to eq('stage' => 'portal', 'reason' => response.parsed_body['failureReason'])
    expect([log.actor_id, log.actor_name, log.ip_address, log.slack_channel]).to all(be_nil)
    expect(log.to_json).not_to include('private-image', member.id.to_s, member.fullname)
  end

  it 'records browser failure codes only and rejects arbitrary or unauthenticated reports' do
    post '/api/fix_tickets/photo_failure', params: { code: 'network', message: 'Bearer private-token' }, as: :json
    expect(response).to have_http_status(:no_content)
    post '/api/fix_tickets/photo_failure', params: { code: 'private-token' }, as: :json
    expect(response).to have_http_status(:unprocessable_content)
    sign_out member
    post '/api/fix_tickets/photo_failure', params: { code: 'read' }, as: :json
    expect(response).to have_http_status(:unauthorized)
    expect(failure_audits.sole.slack_message).to include('connection to the portal failed')
    expect(failure_audits.sole.to_json).not_to include('private-token')
  end

  context 'when writing a ticket', requires_transactions: true do
    it 'shares each anonymous photo under the new root and enforces read scope on every download' do
      SystemConfig.set('slack_channel_tickets', 'C1234567890')
      shop = create(:shop)
      ids = [stage, stage]
      post '/api/fix_tickets', params: { title: 'Drill', description: 'Switch failed', category: 'broken',
        shop_id: shop.id.to_s, submission_key: SecureRandom.uuid, photo_ids: ids }, as: :json
      expect(response).to have_http_status(:ok), response.body
      result = response.parsed_body
      created = FixTicket.find(result.fetch('id'))
      event = FixTicketEvent.where(ticket_id: created.id).first
      expect(client).to receive(:chat_postMessage).with(hash_including(channel: 'C1234567890', thread_ts: nil))
        .and_return('ts' => '100.001', 'channel' => 'C1234567890')
      expect(ToolPhotoFile).to receive(:upload).with('jpeg', filename: 'ticket-photo.jpg',
        channel_id: 'C1234567890', thread_ts: '100.001').twice.and_return('FFIRST', 'FSECOND')
      FixTicketDelivery.call(created, event)
      expect(FixTicketPhotoUpload.count).to eq(0)
      url = "/api/fix_tickets/#{created.id}"
      get url
      expect(response.parsed_body['events'].first['photos']).to eq(ids.map { |id| { 'id' => id, 'status' => 'ready' } })
      expect(response.body).not_to include('FFIRST', member.fullname, member.id.to_s)
      get "#{url}/photos/#{ids.first}"
      expect(response.body).to eq('jpeg')
      expect(response.headers['Cache-Control']).to include('no-store')
      sign_in viewer
      get "#{url}/photos/#{ids.first}"
      expect(response).to have_http_status(:not_found)
      sign_in member
      get "#{path}/photos/#{ids.first}"
      expect(response).to have_http_status(:not_found)
      FixTicketPhotos.deleted('FFIRST')
      get url
      expect(response.parsed_body['events'].first['photos'].pluck('status')).to eq(%w[unavailable ready])
    end

    it 'keeps the resolution note mandatory, supports evidence after closure and prevents replay' do
      ticket.set(assignee_ids: [member.id])
      id = stage
      data = { status: 'resolved', photo_ids: [id], respond_as: 'reporter', submission_key: SecureRandom.uuid }
      patch path, params: data, as: :json
      expect(response).to have_http_status(:unprocessable_entity)
      2.times do
        patch path, params: data.merge(note: 'Fixed'), as: :json
        expect(response).to have_http_status(:ok), response.body
      end
      extra = stage
      post "#{path}/notes", params: { photo_ids: [extra] }, as: :json
      expect(response).to have_http_status(:unprocessable_entity)
      followup = { photo_ids: [extra], respond_as: 'assignee', submission_key: SecureRandom.uuid }
      2.times do
        post "#{path}/notes", params: followup, as: :json
        expect(response).to have_http_status(:ok), response.body
      end
      expect(response.parsed_body['events'].pluck('actor')).to eq(['Reporter', member.fullname])
      expect(ticket.reload.status).to eq('resolved')
    end

    it 'rejects excess, duplicate, foreign or reused selections and checks note permission' do
      ids = Array.new(4) { stage }
      [ids, [ids.first] * 2, [nil]].each do |selection|
        post "#{path}/notes", params: { photo_ids: selection }, as: :json
        expect(response).to have_http_status(:unprocessable_entity)
      end
      ticket.set(public_read_only: true)
      sign_in viewer
      foreign = stage
      post "#{path}/notes", params: { photo_ids: [foreign] }, as: :json
      expect(response).to have_http_status(:forbidden)
      sign_in member
      post "#{path}/notes", params: { photo_ids: [ids.first, foreign] }, as: :json
      expect(response).to have_http_status(:unprocessable_entity)
      expect(FixTicketPhotoUpload.where(claimed: true)).to be_empty
      expect(failure_audits.where('after_snapshot.reason' => FixTicketPhotoFailure::SELECTION).count).to eq(1)
      post "#{path}/notes", params: { photo_ids: ids.first(3) }, as: :json
      expect(response).to have_http_status(:ok), response.body
      post "#{path}/notes", params: { photo_ids: [ids.first] }, as: :json
      expect(response).to have_http_status(:unprocessable_entity)
    end

    it 'discards failed uploads individually and sends no empty public entry' do
      ticket.set(public_read_only: true)
      allow(ToolPhotoFile).to receive(:upload).and_raise(ToolPhotoFile::Unavailable)
      post "#{path}/notes", params: { photo_ids: [stage] }, as: :json
      event = FixTicketEvent.where(ticket_id: ticket.id).first
      FixTicketDelivery.call(ticket, event)
      expect(event.reload.completed_at).to be_present
      expect(event.photos.first['status']).to eq('failed')
      expect(failure_audits.sole.resource_id).to eq(ticket.id)
      get path
      expect(response.parsed_body['events'].first['photos'].first['failureReason']).to include('unavailable')
      sign_in viewer
      get path
      expect(response.parsed_body['events']).to be_empty
    end

    it 'audits each failed transfer once and shows safe details only to the uploader' do
      ticket.set(public_read_only: true)
      SlackUser.create!(member_id: member.id, slack_id: 'UMEMBER')
      allow(FixTicketPhotos).to receive(:notify)
      allow(ToolPhotoFile).to receive(:upload).and_raise(
        ToolPhotoFile::Unavailable.new('missing_scope token=xoxb-private https://signed.example/secret'))
      post "#{path}/notes", params: { note: 'Repair evidence', photo_ids: [stage, stage] }, as: :json
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      2.times { FixTicketPhotoTransfer.new(ticket, event.reload).call }
      expect(failure_audits.map { |log| log.after_snapshot['position'] }).to contain_exactly(1, 2)
      failure_audits.each do |log|
        expect(log.resource_id).to eq(ticket.id)
        expect(log.after_snapshot['reason']).to include('Slack returned missing_scope.', 'app permissions')
        expect(log.to_json).not_to include('UMEMBER', member.id.to_s, member.fullname, 'xoxb', 'signed.example')
      end
      expect(FixTicketPhotos).to have_received(:notify).with('UMEMBER', include('missing_scope')).once
      expect(event.photos.to_json).not_to include('xoxb', 'signed.example')
      get path
      expect(response.parsed_body['events'].sole['photos'].pluck('failureReason')).to eq([failure_audits.first.after_snapshot['reason']] * 2)
      expect(FixSlack.detail(member, ticket.id).to_json).to include('missing_scope')
      sign_in viewer
      get path
      expect(response.body).to include('Repair evidence', 'failed')
      expect(response.body).not_to include('failureReason', 'missing_scope')
      expect(FixSlack.detail(viewer, ticket.id).to_json).not_to include('missing_scope')
    end

    it 'keeps the status, text and good photos when one Slack file is missing' do
      ticket.set(assignee_ids: [member.id], shop_id: create(:shop).id)
      SlackUser.create!(member_id: member.id, slack_id: 'UMEMBER')
      allow(FixTicketPhotos).to receive(:notify)
      allow(ToolPhotoFile).to receive(:import).with('FGOOD', 'UMEMBER').and_return('jpeg')
      allow(ToolPhotoFile).to receive(:import).with('FLOST', 'UMEMBER').and_raise(ToolPhotoFile::Missing)
      FixTicketService.update!(id: ticket.id, actor: member, slack_files: %w[FGOOD FLOST],
        slack_source: 'view', attributes: { status: 'resolved', note: 'Fixed', respond_as: 'reporter' })
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      expect(event.photos.to_json).not_to include('FGOOD', 'FLOST')
      FixTicketDelivery.call(ticket.reload, event)
      expect(ticket.status).to eq('resolved')
      expect(event.reload.note).to eq('Fixed')
      expect(event.photos.pluck('status')).to eq(%w[ready failed])
      expect(FixTicketPhotos).to have_received(:notify).with('UMEMBER', include('Photo 2 failed to upload', 'missing or has expired')).once
      expect(failure_audits.sole.after_snapshot['reason']).to include('missing or has expired')
    end

    it 'reconciles a lost upload response against the existing thread without sharing twice' do
      SystemConfig.set('slack_channel_tickets', 'C1234567890')
      ticket.set(shop_id: create(:shop).id)
      ticket.set(slack_ticket_team_id: 'TTEST', slack_ticket_channel_id: 'C1234567890', slack_ticket_ts: '1.01')
      allow(client).to receive(:chat_getPermalink)
      post "#{path}/notes", params: { photo_ids: [stage] }, as: :json
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      expect(ToolPhotoFile).to receive(:upload).once.and_yield('FCOPY').and_raise(ToolPhotoFile::Unavailable)
      allow(ToolPhotoFile).to receive(:verify).with('FCOPY').and_raise(ToolPhotoFile::Unavailable)
      expect { FixTicketDelivery.call(ticket, event) }.to raise_error(ToolPhotoFile::Unavailable)
      expect(event.reload.photos.to_json).not_to include('FCOPY')
      allow(ToolPhotoFile).to receive(:verify).with('FCOPY').and_return(
        'shares' => { 'public' => { 'C1234567890' => [{ 'thread_ts' => '1.01' }] } })
      FixTicketDelivery.call(ticket, event)
      expect(event.reload.photos.pluck('status')).to eq(['ready'])
      expect(failure_audits).to be_empty
      expect(FixTicketPhotoUpload.count).to eq(0)
    end

    it 'preserves the original safe Slack cause through a retry and audits only the final failure' do
      post "#{path}/notes", params: { photo_ids: [stage] }, as: :json
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      expect(ToolPhotoFile).to receive(:upload).once.and_yield('FALLOCATED')
        .and_raise(ToolPhotoFile::Unavailable.new('not_in_channel?token=private'))
      allow(ToolPhotoFile).to receive(:verify).and_raise(ToolPhotoFile::Unavailable.new(:timeout))
      expect { FixTicketPhotoTransfer.new(ticket, event).call }.to raise_error(ToolPhotoFile::Unavailable)
      expect(failure_audits).to be_empty
      expect(event.reload.photos.to_json).not_to include('private', 'FALLOCATED')
      allow(ToolPhotoFile).to receive(:verify).and_raise(ToolPhotoFile::Missing)
      FixTicketPhotoTransfer.new(ticket, event.reload).call
      reason = failure_audits.sole.after_snapshot.fetch('reason')
      expect(reason).to include('not_in_channel', 'missing or has expired')
      expect(event.reload.photos.sole['reason']).to eq(reason)
      expect(failure_audits.sole.to_json).not_to include('private', 'FALLOCATED')
    end

    it 'imports one independent copy and caption from a linked non-reader without echoing or giving access' do
      ticket.set(slack_ticket_team_id: 'TTEST', slack_ticket_channel_id: 'C1234567890', slack_ticket_ts: '1.01')
      SystemConfig.set('slack_channel_tickets', 'C1234567890')
      SlackUser.create!(member_id: viewer.id, slack_id: 'U1234567890')
      allow(ToolPhotoFile).to receive(:import).and_return('jpeg')
      allow(ToolPhotoFile).to receive(:import).with('FBAD', anything).and_raise(ToolPhotoFile::Invalid)
      allow(FixTicketPhotos).to receive(:notify)
      message = { 'channel' => ticket.slack_ticket_channel_id, 'thread_ts' => '1.01', 'ts' => '1.02',
        'user' => 'U1234567890', 'text' => 'Belt fitted', 'files' => %w[FBAD FA FB FC FD].map { |id| { 'id' => id, 'mimetype' => 'image/jpeg' } } }
      message['files'][1].delete('mimetype')
      message['files'] << message['files'][1].dup
      2.times { FixTicketPhotos.import_reply!(team: 'TTEST', message: message) }
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      expect(event.photos.size).to eq(3)
      expect(FixTicketPhotos).to have_received(:notify).with('U1234567890', include('1, 5')).once
      expect(failure_audits.map { |log| log.after_snapshot['position'] }).to contain_exactly(1, 5)
      expect(failure_audits.map(&:slack_message).join).to include('JPEG or PNG', 'Only three')
      expect(ToolPhotoFile).to have_received(:import).with('FA', 'U1234567890').once
      expect(ToolPhotoFile).to receive(:upload).with('jpeg', filename: 'ticket-photo.jpg').exactly(3).times.and_return('FA1', 'FB1', 'FC1')
      FixTicketDelivery.call(ticket, event)
      FixTicketPhotos.deleted('FA')
      get path
      expect(response.parsed_body['events'].first).to include('actor' => viewer.fullname, 'note' => 'Belt fitted')
      expect(response.parsed_body['events'].first['photos'].pluck('status')).to eq(['ready'] * 3)
      sign_in viewer
      get path
      expect(response).to have_http_status(:not_found)
    end

    it 'labels a direct reply by name alone and ignores expired, unlinked or unrelated senders' do
      ticket.set(slack_ticket_team_id: 'TTEST', slack_ticket_channel_id: 'CFIX', slack_ticket_ts: '1.01')
      SlackUser.create!(member_id: member.id, slack_id: 'UACTIVE')
      viewer.set(expirationTime: 1.day.ago.to_i * 1000)
      SlackUser.create!(member_id: viewer.id, slack_id: 'UEXPIRED')
      message = { 'channel' => 'CFIX', 'thread_ts' => '1.01', 'ts' => '1.02', 'user' => 'UACTIVE',
        'text' => 'After the repair', 'files' => [{ 'id' => 'F1' }] }
      expect(ToolPhotoFile).to receive(:import).with('F1', 'UACTIVE').once.and_return('jpeg')
      [{ 'user' => 'UEXPIRED' }, { 'user' => 'UUNKNOWN' }, { 'thread_ts' => '1.99' }].each do |overrides|
        FixTicketPhotos.import_reply!(team: 'TTEST', message: message.merge(overrides))
      end
      expect(FixTicketEvent.where(ticket_id: ticket.id)).to be_empty
      FixTicketPhotos.import_reply!(team: 'TTEST', message: message)
      event = FixTicketEvent.where(ticket_id: ticket.id).sole
      FixTicketDelivery.call(ticket, event)
      get path
      expect(response.parsed_body).not_to have_key('reporter')
      expect(response.parsed_body.fetch('events').sole).to include('actor' => member.fullname, 'kind' => 'slack_photo')
      expect(response.body).not_to include('Reporter', member.id.to_s, 'UACTIVE')
    end

    it 'ignores ambiguous thread roots before retrieving the image' do
      root = { slack_ticket_team_id: 'TTEST', slack_ticket_channel_id: 'CFIX', slack_ticket_ts: '1.01' }
      ticket.set(root)
      create(:fix_ticket, **root, reporter_id: viewer.id)
      SlackUser.create!(member_id: member.id, slack_id: 'UACTIVE')
      expect(ToolPhotoFile).not_to receive(:import)
      FixTicketPhotos.import_reply!(team: 'TTEST', message: { 'channel' => 'CFIX', 'thread_ts' => '1.01',
        'ts' => '1.02', 'user' => 'UACTIVE', 'files' => [{ 'id' => 'F1' }] })
      expect(FixTicketEvent.count).to eq(0)
    end
  end
end
