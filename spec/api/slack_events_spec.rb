require 'swagger_helper'

RSpec.describe 'Signed Slack events', type: :request do
  let(:secret) { 'isolated-slack-events-secret' }
  let(:event) { { type: 'message', channel: 'CFIX12345', user: 'U123', ts: '2.001', thread_ts: '1.001',
    text: 'Replaced belt', files: [{ id: 'F123', mimetype: 'image/jpeg' }] } }
  let(:callback) { { type: 'event_callback', team_id: 'T123', event_id: 'Ev123', event: event } }
  before do
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('SLACK_SIGNING_SECRET').and_return(secret)
    allow(ENV).to receive(:[]).with('SLACK_TEAM_ID').and_return('T123')
    allow(REDIS).to receive(:set).and_return(true)
    allow(FixSlackMessageJob).to receive(:perform_later).and_return(true)
  end
  def send_event(payload, valid: true)
    body = payload.to_json
    timestamp = Time.current.to_i.to_s
    signature = "v0=#{OpenSSL::HMAC.hexdigest('SHA256', secret, "v0:#{timestamp}:#{body}")}"
    post '/slack/events', params: body, headers: { 'CONTENT_TYPE' => 'application/json',
      'X-Slack-Request-Timestamp' => timestamp, 'X-Slack-Signature' => valid ? signature : 'invalid' }
  end
  path '/slack/events' do
    post 'Verify Slack Events API deliveries and route supported events', operation: { servers: [{ url: '/' }] } do
      tags 'Slack'
      operationId 'slackEvents'
      security []
      consumes 'application/json'
      produces 'application/json'
      description 'Requires a valid Slack v0 signature over the raw body and a timestamp within five minutes. ' \
        'Deduplicates supported event callbacks by event_id. Handles team_join, user_change and file_deleted synchronously. ' \
        'For the configured workspace, queues potential human ticket photo replies and top-level Slack message shares, ' \
        'including delayed message_changed previews. The job checks the configured channel and imports only eligible ' \
        'direct photo replies. Verified original authors may receive a private invitation when the resolved RM and Fix ' \
        'Tickets channels differ. A forward alone never creates a ticket. Bot and unsupported events are ignored.'
      parameter name: :'X-Slack-Request-Timestamp', in: :header, required: true, schema: { type: :string }
      parameter name: :'X-Slack-Signature', in: :header, required: true, schema: { type: :string }
      parameter name: :body, in: :body, required: true, schema: { type: :object, required: ['type'], properties: {
        type: { type: :string, example: 'event_callback' }, challenge: { type: :string, description: 'For url_verification.' },
        team_id: { type: :string, description: 'Required to process ticket events.' },
        event_id: { type: :string, description: 'Required for supported event callbacks.' },
        event: { type: :object, required: ['type'], properties: {
          type: { type: :string }, subtype: { type: :string }, channel: { type: :string }, ts: { type: :string },
          thread_ts: { type: :string }, user: { oneOf: [{ type: :string }, { type: :object }] }, text: { type: :string },
          file_id: { type: :string }, files: { type: :array, items: { type: :object } },
          attachments: { type: :array, items: { type: :object }, description: 'Slack-generated message share or unfurl metadata.' },
          message: { type: :object, description: 'Nested message for delayed previews.' }
        } }
      } }
      response '200', 'Empty acknowledgment, or JSON containing the challenge for URL verification' do
        it 'acknowledges a signed photo reply without waiting for downloads' do |example|
          send_event(callback)
          assert_response_matches_metadata(example.metadata)
          expect(response.body).to be_empty
          expect(FixSlackMessageJob).to have_received(:perform_later).with('T123', hash_including('thread_ts' => '1.001'))
        end
        it 'returns the supplied challenge' do |example|
          send_event({ type: 'url_verification', challenge: 'verify' })
          assert_response_matches_metadata(example.metadata)
          expect(response.parsed_body).to eq('challenge' => 'verify')
        end
      end
      response '400', 'Invalid JSON or missing event ID' do
        schema type: :object, required: ['error'], properties: { error: { type: :string } }
        it 'requires a delivery identifier' do |example|
          send_event(callback.except(:event_id))
          assert_response_matches_metadata(example.metadata)
        end
      end
      response '403', 'Invalid signature, missing signing secret or stale timestamp' do
        schema type: :object, required: ['error'], properties: { error: { type: :string } }
        it 'rejects invalid signatures before queueing' do |example|
          send_event(callback, valid: false)
          assert_response_matches_metadata(example.metadata)
          expect(FixSlackMessageJob).not_to have_received(:perform_later)
        end
      end
      response '503', 'Delivery already in progress or enqueue refused, retry later' do
        it 'lets Slack retry an in-progress delivery' do |example|
          allow(REDIS).to receive(:set).and_return(false)
          allow(REDIS).to receive(:get).and_return('processing')
          send_event(callback)
          assert_response_matches_metadata(example.metadata)
          expect(FixSlackMessageJob).not_to have_received(:perform_later)
        end
      end
    end
  end
end
