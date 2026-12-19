require 'rails_helper'

class ValidatorEmailDeliverabilityModel
  include ActiveModel::Model
  include ActiveModel::Validations

  attr_accessor :email

  validates :email, email_deliverability: true
end

RSpec.describe EmailDeliverabilityValidator do
  subject(:model) { ValidatorEmailDeliverabilityModel.new(email: email) }

  before do
    allow(ENV).to receive(:[]).and_call_original
  end

  context "when SKIP_EMAILVALIDATION is set" do
    let(:email) { "bad@example.invalid" }

    it "skips deliverability checks and accepts the email" do
      allow(ENV).to receive(:[]).with("SKIP_EMAILVALIDATION").and_return("true")
      expect(ValidEmail2::Address).not_to receive(:new)

      expect(model).to be_valid
    end
  end

  context "when SKIP_EMAILVALIDATION is not set" do
    let(:email) { "test@example.com" }

    let(:dns) { instance_double(Resolv::DNS) }
    let(:records) { Resolv::DNS::Resource::IN }
    let(:mx) { records::MX.new(10, Resolv::DNS::Name.create("mail.example.com.")) }

    before do
      allow(ENV).to receive(:[]).with("SKIP_EMAILVALIDATION").and_return(nil)
      ValidEmail2::Dns.clear_cache
      allow(Resolv::DNS).to receive(:open).and_yield(dns)
      allow(dns).to receive(:timeouts=)
      allow(dns).to receive(:getresources).and_return([])
    end

    after { ValidEmail2::Dns.clear_cache }

    it "accepts an MX record through valid_email2 without invoking the fallback" do
      allow(dns).to receive(:getresources).with("example.com", records::MX).and_return([mx])
      expect(Resolv::DNS).not_to receive(:open).with(hash_including(timeouts: 2))

      expect(model).to be_valid
    end

    it "rejects a domain with no MX, A or AAAA records" do
      expect(model).not_to be_valid
      expect(model.errors[:email]).to eq([described_class::UNDELIVERABLE_MESSAGE])
    end

    it "rejects NXDOMAIN without retrying through public resolvers" do
      allow(dns).to receive(:getresources).and_raise(Resolv::ResolvError, "NXDOMAIN")
      expect(Resolv::DNS).not_to receive(:open).with(hash_including(nameserver: ["8.8.8.8", "1.1.1.1"]))

      expect(model).not_to be_valid
      expect(model.errors[:email]).to eq([described_class::UNDELIVERABLE_MESSAGE])
    end

    { A: "192.0.2.1", AAAA: "2001:db8::1" }.each do |type, address|
      it "accepts a domain with only an #{type} record" do
        resource = records.const_get(type)
        allow(dns).to receive(:getresources).with("example.com", resource).and_return([resource.new(address)])

        expect(model).to be_valid
      end
    end

    it "recovers from a resolver error using the alternate nameservers" do
      allow(dns).to receive(:getresources).and_raise(Resolv::ResolvError, "SERVFAIL")
      alternate = instance_double(Resolv::DNS)
      expect(Resolv::DNS).to receive(:open).with(hash_including(nameserver: ["8.8.8.8", "1.1.1.1"])).and_yield(alternate)
      expect(alternate).to receive(:getresources).with("example.com", records::MX).and_return([mx])

      expect(model).to be_valid
    end

    it "reports a temporary failure when the resolver raises a timeout" do
      allow(dns).to receive(:getresources).and_raise(Resolv::ResolvTimeout)

      expect(model).not_to be_valid
      expect(model.errors[:email]).to eq([described_class::TEMPFAIL_MESSAGE])
    end
  end
end
