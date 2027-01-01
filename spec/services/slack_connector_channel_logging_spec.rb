require 'rails_helper'

RSpec.describe 'Slack channel error logging' do
  let(:connector) { Service::SlackConnector }
  let(:client) { connector.client }
  let(:stubs) { Faraday::Adapter::Test::Stubs.new }

  around do |example|
    previous = ENV.to_h.slice('SLACK_ENV', 'SLACK_BOT_TOKEN', 'SLACK_ADMIN_TOKEN')
    ENV['SLACK_ENV'] = 'production'
    ENV['SLACK_BOT_TOKEN'] = 'xoxb-test-secret'
    ENV['SLACK_ADMIN_TOKEN'] = 'xoxp-test-secret'
    example.run
  ensure
    %w[SLACK_ENV SLACK_BOT_TOKEN SLACK_ADMIN_TOKEN].each { |key| ENV[key] = previous[key] }
  end

  before do
    allow(Rails.logger).to receive(:error)
    allow(Slack::Web::Client).to receive(:new).and_wrap_original do |original, *arguments|
      sdk_client = original.call(*arguments)
      sdk_client.send(:connection).builder.adapter(:test, stubs)
      sdk_client
    end
    allow(connector).to receive(:logs_channel).and_return('portal-logs')
    allow(connector).to receive(:send_slack_message)
  end

  def reject_request(operation, method: :post, error: 'channel_not_found')
    requests = []
    stubs.public_send(method, "/api/#{operation}") do |env|
      requests << Faraday::Utils.parse_nested_query(env.body)
      [200, { 'Content-Type' => 'application/json' }, { ok: false, error: error, token: 'response-secret' }.to_json]
    end
    requests
  end

  def list_channels(channels)
    stubs.post('/api/conversations.list') do
      [200, { 'Content-Type' => 'application/json' }, { ok: true, channels: channels }.to_json]
    end
  end

  [nil, 'general', '#general', 'C12345678'].each do |channel|
    it "logs the actual channel #{channel.inspect} from a provider rejection" do
      reject_request('chat.postMessage')
      expect do
        # Low-level post also covers nil; generated SDK helpers reject nil before HTTP.
        expect { client.post('chat.postMessage', channel: channel, text: 'private message') }
          .to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
      end.to output(a_string_including('[SlackChannelNotFound]', '"operation":"chat.postMessage"',
        "\"channel\":#{channel.to_json}")).to_stderr
      expect(Rails.logger).to have_received(:error).with(a_string_including("\"channel\":#{channel.to_json}"))
      expect(Rails.logger).not_to have_received(:error).with(a_string_including('private message'))
      expect(Rails.logger).not_to have_received(:error).with(a_string_including('response-secret'))
      expect(Rails.logger).not_to have_received(:error).with(a_string_including('test-secret'))
      expect(connector).to have_received(:send_slack_message).once.with(
        a_string_including('"operation":"chat.postMessage"', "\"channel\":#{channel.to_json}"), 'portal-logs'
      )
    end
  end

  it 'logs a missing channel parameter as null' do
    reject_request('conversations.list', method: :get)
    expect do
      expect { client.get('conversations.list') }.to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel":null', '"operation":"conversations.list"')).to_stderr
  end

  it 'logs string-keyed channel parameters on direct requests' do
    reject_request('chat.delete', method: :delete)
    expect do
      expect { client.delete('chat.delete', 'channel' => 'C12345678', 'ts' => '123.456') }
        .to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel":"C12345678"', '"operation":"chat.delete"')).to_stderr
  end

  it 'respects an explicit public-only lookup on the shared client' do
    stubs.post('/api/conversations.list') do |env|
      expect(Faraday::Utils.parse_nested_query(env.body)['types']).to eq('public_channel')
      [200, { 'Content-Type' => 'application/json' },
        { ok: true, channels: [{ id: 'C12345678', name: 'wood-shop' }] }.to_json]
    end

    result = client.conversations_id(channel: '#wood-shop', id_types: 'public_channel')
    expect(result['channel']['id']).to eq('C12345678')
  end

  describe 'checkout announcement edits' do
    before do
      allow(Rails.env).to receive(:test?).and_return(false)
      allow(connector).to receive(:send_slack_message).and_call_original
    end

    it 'updates the original message when the private channel appears on a later page' do
      stubs.post('/api/conversations.list') do |env|
        query = Faraday::Utils.parse_nested_query(env.body)
        types = query.fetch('types', 'public_channel').split(',')
        expect(types).to include('public_channel')
        channels = []
        if query['cursor'] == 'next' && types.include?('private_channel')
          channels << { id: 'G12345678', name: 'members_relations', is_private: true }
        end
        cursor = query['cursor'].blank? ? 'next' : ''
        [200, { 'Content-Type' => 'application/json' },
          { ok: true, channels: channels, response_metadata: { next_cursor: cursor } }.to_json]
      end
      edits = []
      stubs.post('/api/chat.update') do |env|
        edits << Faraday::Utils.parse_nested_query(env.body)
        [200, { 'Content-Type' => 'application/json' }, { ok: true }.to_json]
      end

      connector.update_slack_message('#members_relations', '123.456', 'Checkout completed')

      expect(edits).to contain_exactly(hash_including('channel' => 'G12345678',
        'ts' => '123.456', 'text' => 'Checkout completed'))
      expect(edits.first).not_to have_key('id_types')
      expect(connector).not_to have_received(:send_slack_message)
    end

    [
      ['the SDK cannot resolve the channel', [], Slack::Web::Api::Errors::SlackError],
      ['Slack rejects the resolved channel ID', [{ id: 'C12345678', name: 'wood-shop' }], Slack::Web::Api::Errors::ChannelNotFound]
    ].each do |scenario, channels, error_class|
      it "posts the original channel name to the configured logs channel when #{scenario}" do
        list_channels(channels)
        edits = reject_request('chat.update')
        posts = []
        stubs.post('/api/chat.postMessage') do |env|
          posts << Faraday::Utils.parse_nested_query(env.body)
          [200, { 'Content-Type' => 'application/json' }, { ok: true }.to_json]
        end

        expect do
          expect { connector.update_slack_message('#wood-shop', '123.456', 'Private checkout details') }
            .to raise_error(error_class, 'channel_not_found') { |error| expect(error).to be_instance_of(error_class) }
        end.to output(a_string_including('"channel":"#wood-shop"')).to_stderr

        expect(posts).to contain_exactly(hash_including('channel' => 'portal-logs',
          'text' => a_string_including('channel_not_found', '"operation":"chat.update"', '"channel":"#wood-shop"')))
        expect(posts.first.fetch('text')).not_to match(/Private checkout details|response-secret|test-secret/)
        expect(edits.map { |edit| edit.fetch('channel') }).to eq(channels.map { |channel| channel.fetch(:id) })
      end
    end

    it 'retains the edit error and stops reporting if the logs channel also rejects the post' do
      list_channels([{ id: 'C12345678', name: 'wood-shop' }])
      reject_request('chat.update')
      posts = reject_request('chat.postMessage')

      expect do
        expect { connector.update_slack_message('#wood-shop', '123.456', 'Changed') }
          .to raise_error(Slack::Web::Api::Errors::ChannelNotFound) { |error|
            expect(error.response.env.url.path).to eq('/api/chat.update')
          }
      end.to output(a_string_including('"channel":"#wood-shop"', '"channel":"portal-logs"')).to_stderr
      expect(posts.map { |post| post.fetch('channel') }).to eq(%w[portal-logs portal-logs])
      expect(connector).to have_received(:send_slack_message).once
    end
  end

  it 'reports SDK name resolution failures for other channel operations' do
    list_channels([])
    expect do
      expect { client.chat_delete(channel: '#old-shop', ts: '123.456') }
        .to raise_error(Slack::Web::Api::Errors::SlackError, 'channel_not_found')
    end.to output(a_string_including('"channel":"#old-shop"')).to_stderr
    expect(connector).to have_received(:send_slack_message).once.with(
      a_string_including('"channel":"#old-shop"'), 'portal-logs'
    )
  end

  it 'covers the admin client and channel ID arrays' do
    reject_request('canvases.access.set')
    expect do
      expect { connector.admin_client('canvases.access.set').canvases_access_set(
        canvas_id: 'F123', access_level: 'read', channel_ids: ['C12345678'].to_json
      ) }.to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel_ids":', 'C12345678', '"operation":"canvases.access.set"')).to_stderr
  end

  it 'includes the alternate channel_id field without exposing other arguments' do
    reject_request('canvases.create')
    expect do
      expect { client.canvases_create(channel_id: 'C12345678', title: 'Private title') }
        .to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel_id":"C12345678"')).to_stderr
    expect(Rails.logger).not_to have_received(:error).with(a_string_including('Private title'))
  end

  it 'logs the redirected test channel on every rejected posting attempt' do
    ENV['SLACK_ENV'] = 'development'
    requests = reject_request('chat.postMessage')
    expect do
      expect { connector.post_slack_message('Private body', 'general') }
        .to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel":"test_channel"', '"mode":"test"')).to_stderr
    expect(requests.map { |body| body.fetch('channel') }).to eq(%w[test_channel test_channel])
    expect(Rails.logger).to have_received(:error).with(a_string_including('"channel":"test_channel"')).twice
    expect(connector).not_to have_received(:send_slack_message)
  end

  it 'sends one alert after both attempts to post to a channel fail' do
    requests = reject_request('chat.postMessage')
    expect do
      expect { connector.post_slack_message('Private body', '#shop-alerts') }
        .to raise_error(Slack::Web::Api::Errors::ChannelNotFound)
    end.to output(a_string_including('"channel":"#shop-alerts"')).to_stderr
    expect(requests.size).to eq(2)
    expect(connector).to have_received(:send_slack_message).once.with(
      a_string_including('"channel":"#shop-alerts"'), 'portal-logs'
    )
  end

  it 'lets the lookup report the requested name when conversations.list has no channel argument' do
    allow(Service::SlackChannelCache).to receive(:fetch).and_return(nil)
    allow(Honeybadger).to receive(:notify)
    reject_request('conversations.list')
    expect do
      expect(connector.find_channel_id('#wood-shop')).to be_nil
    end.to output(a_string_including('"channel":null')).to_stderr
    expect(connector).to have_received(:send_slack_message).once.with(
      a_string_including('channel="#wood-shop"', 'conversations.list'), 'portal-logs'
    )
  end

  it 'preserves the original exception even when the logger fails' do
    error = Slack::Web::Api::Errors::ChannelNotFound.new('channel_not_found for xoxb-sensitive-token')
    connection = double('connection')
    allow(client).to receive(:connection).and_return(connection)
    allow(connection).to receive(:post).and_raise(error)
    allow(Rails.logger).to receive(:error).and_raise(IOError, 'log unavailable')
    expect do
      expect { client.post('chat.postMessage', channel: 'general') }.to raise_error { |raised| expect(raised).to be(error) }
    end.to output(a_string_including('[FILTERED]')).to_stderr
  end

  it 'leaves unrelated errors and successful responses alone' do
    reject_request('chat.postMessage', error: 'not_in_channel')
    expect do
      expect { client.chat_postMessage(channel: 'general', text: 'Hello') }
        .to raise_error(Slack::Web::Api::Errors::NotInChannel)
    end.to output('').to_stderr
    stubs.post('/api/chat.postMessage') do
      [200, { 'Content-Type' => 'application/json' }, { ok: true, channel: 'C12345678', ts: '123.456' }.to_json]
    end
    expect(client.chat_postMessage(channel: 'general', text: 'Hello').ts).to eq('123.456')
    expect(Rails.logger).not_to have_received(:error)
    expect(connector).not_to have_received(:send_slack_message)
  end
end
