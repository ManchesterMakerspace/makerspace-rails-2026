require 'spec_helper'
require 'json'
require 'yaml'

RSpec.describe 'Slack configuration for tool photos' do
  %w[config/slack_scopes.example.yml slack-bot-manifest.json].each do |path|
    it "includes the bot permissions and deletion event in #{path}" do
      source = File.read(File.expand_path("../../#{path}", __dir__))
      config = path.end_with?('.json') ? JSON.parse(source) : YAML.safe_load(source)

      expect(config.dig('oauth_config', 'scopes', 'bot')).to include('files:write', 'files:read')
      expect(config.dig('settings', 'event_subscriptions', 'bot_events')).to include('file_deleted')
    end
  end
end
