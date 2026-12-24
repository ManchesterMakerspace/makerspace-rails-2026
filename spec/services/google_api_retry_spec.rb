require "rails_helper"

RSpec.describe "Google Workspace request retries" do
  let(:calendar) { Service::GoogleWorkspace.calendar }
  let(:stubs) { Faraday::Adapter::Test::Stubs.new }
  let(:requests) { [] }

  before do
    allow(calendar.authorization).to receive(:apply!)
    client = Faraday.new { |connection| connection.adapter :test, stubs }
    allow(calendar).to receive(:client).and_return(client)
  end

  def respond_with(*statuses)
    stubs.get(%r{/calendar/v3/colors}) do
      status = statuses.shift || raise("Unexpected additional Google request")
      requests << status
      body = status == 200 ? { kind: "calendar#colors" } : { error: { code: status, message: "Failed" } }
      [status, { "Content-Type" => "application/json" }, body.to_json]
    end
  end

  it "propagates server failures immediately with the application's default settings" do
    respond_with(503)
    expect { calendar.get_color }.to raise_error(Google::Apis::ServerError)
    expect(requests).to eq([503])
  end

  it "reattempts authorization once with refreshable credentials" do
    respond_with(401, 200)
    expect(calendar.get_color.kind).to eq("calendar#colors")
    expect(requests).to eq([401, 200])
    expect(calendar.authorization).to have_received(:apply!).twice
  end

  context "with one HTTP retry enabled" do
    before do
      calendar.request_options.retries = 1
      calendar.request_options.base_interval = 0
    end

    it "recovers from a transient server failure" do
      respond_with(503, 200)
      expect(calendar.get_color.kind).to eq("calendar#colors")
      expect(requests).to eq([503, 200])
    end

    it "stops when the retry budget is exhausted" do
      respond_with(503, 503)
      expect { calendar.get_color }.to raise_error(Google::Apis::ServerError)
      expect(requests).to eq([503, 503])
    end

    it "does not retry bad requests" do
      respond_with(400)
      expect { calendar.get_color }.to raise_error(Google::Apis::ClientError)
      expect(requests).to eq([400])
    end
  end
end
