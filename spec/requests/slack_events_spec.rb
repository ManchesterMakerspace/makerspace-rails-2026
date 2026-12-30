require 'rails_helper'
require 'benchmark'

RSpec.describe 'Slack Events API', type: :request do
  let(:secret) { 'signing-secret' }

  before do
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_SIGNING_SECRET').and_return(secret)
    allow(ENV).to receive(:[]).with('SLACK_TEAM_ID').and_return('T123')
    allow(REDIS).to receive(:set).and_return(true)
    allow(REDIS).to receive(:get)
    allow(REDIS).to receive(:del)
    allow(Service::SlackUserEvents).to receive(:process)
  end

  def signed_headers(body, timestamp: Time.now.to_i)
    signature = OpenSSL::HMAC.hexdigest('SHA256', secret, "v0:#{timestamp}:#{body}")
    {
      'CONTENT_TYPE' => 'application/json',
      'X-Slack-Request-Timestamp' => timestamp.to_s,
      'X-Slack-Signature' => "v0=#{signature}"
    }
  end

  it 'answers Slack URL verification challenges' do
    body = { type: 'url_verification', challenge: 'challenge-token' }.to_json

    post '/slack/events', params: body, headers: signed_headers(body)

    expect(response).to have_http_status(:ok)
    expect(response.parsed_body).to eq('challenge' => 'challenge-token')
  end

  it 'routes a signed file deletion to the tool galleries and ticket photos' do
    body = { type: 'event_callback', team_id: 'T123', event_id: 'Ev-file', event: { type: 'file_deleted', file_id: 'F123' } }.to_json
    expect(ToolPhotos).to receive(:deleted).with('F123').once
    expect(FixTicketPhotos).to receive(:deleted).with('F123').once
    post '/slack/events', params: body, headers: signed_headers(body)
    expect(response).to have_http_status(:ok)
    expect(Service::SlackUserEvents).not_to have_received(:process)
  end

  it 'does not remove a ticket photo on behalf of a different workspace' do
    body = { type: 'event_callback', team_id: 'TOTHER', event_id: 'Ev-file', event: { type: 'file_deleted', file_id: 'F123' } }.to_json
    allow(ToolPhotos).to receive(:deleted)
    expect(FixTicketPhotos).not_to receive(:deleted)
    post '/slack/events', params: body, headers: signed_headers(body)
    expect(response).to have_http_status(:ok)
  end

  it 'queues one sanitized photo reply without doing Slack lookups before acknowledgment' do
    event = { type: 'message', user: 'U123', channel: 'C123', ts: '2.001', thread_ts: '1.001',
      text: 'Fixed', files: [{ id: 'F123', url_private: 'private' }] }
    body = { type: 'event_callback', team_id: 'T123', event_id: 'Ev-reply', event: event }.to_json
    allow(REDIS).to receive(:set).and_return(true, true, false)
    allow(REDIS).to receive(:get).and_return(Slack::EventsController::COMPLETED_STATE)
    expect(Service::SlackConnector).not_to receive(:client)
    expect(FixSlackMessageJob).to receive(:perform_later).once.with('T123',
      event.except(:type).merge(files: [{ id: 'F123' }]).deep_stringify_keys).and_return(true)
    2.times { post '/slack/events', params: body, headers: signed_headers(body) }
    expect(response).to have_http_status(:ok)
  end

  it 'releases the event for Slack redelivery if the message cannot be queued' do
    event = { type: 'message', user: 'U123', channel: 'C123', ts: '2.001', attachments: [{ is_share: true }] }
    body = { type: 'event_callback', team_id: 'T123', event_id: 'Ev-forward', event: event }.to_json
    allow(FixSlackMessageJob).to receive(:perform_later).and_return(false)
    post '/slack/events', params: body, headers: signed_headers(body)
    expect(response).to have_http_status(:service_unavailable)
    expect(REDIS).to have_received(:del).with("slack_event/#{Digest::SHA256.hexdigest('Ev-forward')}")
  end

  it 'processes supported member events before acknowledging them' do
    event = { type: 'team_join', user: { id: 'U123' } }
    body = { type: 'event_callback', event_id: 'Ev123', event: event }.to_json

    post '/slack/events', params: body, headers: signed_headers(body)

    expect(response).to have_http_status(:ok)
    expect(Service::SlackUserEvents).to have_received(:process)
      .with(event.deep_stringify_keys, event_id: 'Ev123')
    expect(REDIS).to have_received(:set).with(
      "slack_event/#{Digest::SHA256.hexdigest('Ev123')}",
      Slack::EventsController::COMPLETED_STATE,
      xx: true,
      ex: Slack::EventsController::EVENT_DEDUPLICATION_TTL
    )
  end

  it 'acknowledges a redelivered event once the first attempt has completed' do
    event = { type: 'team_join', user: { id: 'U123' } }
    body = { type: 'event_callback', event_id: 'Ev-duplicate', event: event }.to_json
    allow(REDIS).to receive(:set).and_return(true, false)
    allow(REDIS).to receive(:get).and_return(Slack::EventsController::COMPLETED_STATE)

    2.times { post '/slack/events', params: body, headers: signed_headers(body) }

    expect(response).to have_http_status(:ok)
    expect(Service::SlackUserEvents).to have_received(:process).once
  end

  it 'immediately responds 503 for a redelivery while the first attempt is still running, without blocking' do
    event = { type: 'user_change', user: { id: 'U123' } }
    body = { type: 'event_callback', event_id: 'Ev-in-progress', event: event }.to_json
    allow(REDIS).to receive(:set).and_return(false)
    allow(REDIS).to receive(:get).and_return(Slack::EventsController::PROCESSING_STATE)

    elapsed = Benchmark.realtime do
      post '/slack/events', params: body, headers: signed_headers(body)
    end

    expect(response).to have_http_status(:service_unavailable)
    expect(Service::SlackUserEvents).not_to have_received(:process)
    expect(elapsed).to be < 0.5
  end

  it 'releases the dedup key and does not acknowledge when processing fails, so Slack redelivery can retry' do
    event = { type: 'team_join', user: { id: 'U123' } }
    body = { type: 'event_callback', event_id: 'Ev-fails', event: event }.to_json
    allow(Service::SlackUserEvents).to receive(:process).and_raise(StandardError, 'boom')

    begin
      post '/slack/events', params: body, headers: signed_headers(body)
    rescue StandardError
      nil # Rails' request-spec middleware stack may or may not re-raise; either way is fine here.
    end

    expect(response).not_to have_http_status(:ok)
    expect(REDIS).to have_received(:del).with("slack_event/#{Digest::SHA256.hexdigest('Ev-fails')}")
  end

  it 'rejects callbacks without an event ID' do
    body = { type: 'event_callback', event: { type: 'team_join', user: { id: 'U123' } } }.to_json

    post '/slack/events', params: body, headers: signed_headers(body)

    expect(response).to have_http_status(:bad_request)
    expect(Service::SlackUserEvents).not_to have_received(:process)
  end

  it 'rejects invalid signatures' do
    body = { type: 'event_callback', event: {} }.to_json

    post '/slack/events', params: body, headers: signed_headers(body).merge(
      'X-Slack-Signature' => 'v0=invalid'
    )

    expect(response).to have_http_status(:forbidden)
  end
end
