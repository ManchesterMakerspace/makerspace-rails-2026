require 'rails_helper'

RSpec.describe Service::WeeklyUsageReport do
  # A Wednesday, 11:00 UTC (the scheduled time).
  let(:now) { Time.utc(2026, 12, 2, 11, 0, 0) }
  let(:channel) { Service::SlackConnector.membership_channel }
  let(:posts) { [] }

  around { |example| travel_to(now) { example.run } }

  before do
    allow(Service::SlackConnector).to receive(:send_slack_message) { |message, destination| posts << [message, destination] }
  end

  # Records a check-in `ago` before now, with the time in the field and unit given.
  def checkin(name, ago, field: 'timeOf', unit: :ms)
    seconds = (now - ago).to_i
    Mongoid.default_client[:checkins].insert_one(
      { 'name' => name, field => unit == :ms ? seconds * 1000 : seconds }
    )
  end

  def visits(name, *agos, **options)
    agos.each { |ago| checkin(name, ago, **options) }
  end

  def count
    described_class.new(now: now).active_members
  end

  describe 'who counts as actively using the space' do
    it 'needs three counted check-ins in the past month' do
      visits('Frequent Person', 2.days, 9.days, 20.days)
      visits('Occasional Person', 2.days, 9.days)

      expect(count).to eq(1)
    end

    it 'counts several taps within a day as one visit' do
      visits('Busy Person', 1.day + 1.hour, 1.day + 30.minutes, 1.day, 5.days + 2.hours, 5.days)

      expect(count).to eq(0)
    end

    it 'needs more than 24 hours after the last counted check-in, not the last tap' do
      # Counted: 10 days ago; not counted: 24 hours later exactly; counted: a second later (more
      # than 24 hours after the counted one); then 5 days ago, counted.
      visits('Exact Gap', 10.days, 10.days - 24.hours, 10.days - 24.hours - 1.second, 5.days)
      expect(count).to eq(1)

      # Taps 20 hours apart: the second is within 24 hours of the counted first and does not
      # count; the third is 40 hours after the first, so it does. Only two visits.
      Mongoid.default_client[:checkins].delete_many({})
      visits('Chained Person', 10.days, 10.days - 20.hours, 10.days - 40.hours)
      expect(count).to eq(0)
    end

    it 'reads times in either field and either unit' do
      checkin('Mixed Units', 3.days, field: 'timeOf', unit: :ms)
      checkin('Mixed Units', 8.days, field: 'timeOf', unit: :seconds)
      checkin('Mixed Units', 15.days, field: 'time', unit: :ms)
      checkin('Legacy Seconds', 3.days, field: 'time', unit: :seconds)
      checkin('Legacy Seconds', 8.days, field: 'time', unit: :seconds)
      checkin('Legacy Seconds', 15.days, field: 'time', unit: :ms)

      expect(count).to eq(2)
    end

    it 'prefers timeOf when a record has both fields' do
      Mongoid.default_client[:checkins].insert_many([
        { 'name' => 'Both Fields', 'timeOf' => (now - 3.days).to_i * 1000, 'time' => 1_000_000_000 },
        { 'name' => 'Both Fields', 'timeOf' => (now - 8.days).to_i, 'time' => 1_000_000_000 },
        { 'name' => 'Both Fields', 'timeOf' => (now - 15.days).to_i * 1000, 'time' => 1_000_000_000 }
      ])

      expect(count).to eq(1)
    end

    it 'ignores check-ins older than a month and in the future' do
      visits('Lapsed Person', 2.days, 9.days, 32.days)
      visits('Future Person', 2.days, 9.days, -3.days)
      visits('Old Time Field', 2.days, 9.days)
      Mongoid.default_client[:checkins].insert_one(
        { 'name' => 'Old Time Field', 'timeOf' => (now - 40.days).to_i * 1000, 'time' => (now - 3.days).to_i * 1000 }
      )

      expect(count).to eq(0)
    end

    it 'leaves out the Landlord names, however they are cased, and records without a name' do
      ['Landlords Fob', "Landlord's Fob 2", 'Landlord Fob', 'LANDLORDS FOB'].each { |name| visits(name, 2.days, 9.days, 20.days) }
      visits('', 2.days, 9.days, 20.days)
      Mongoid.default_client[:checkins].insert_many([
        { 'timeOf' => (now - 2.days).to_i * 1000 }, { 'timeOf' => (now - 9.days).to_i * 1000 },
        { 'timeOf' => (now - 20.days).to_i * 1000 }
      ])
      visits('Real Person', 2.days, 9.days, 20.days)

      expect(count).to eq(1)
    end
  end

  describe '#message' do
    it 'gives the count and a link to the analytics page built from the configured base URL, and no names' do
      visits('Secret Name', 2.days, 9.days, 20.days)

      message = described_class.new(now: now).message(count)

      expect(message).to eq(
        "We have had 1 member actively using the makerspace the past 1 month\n" \
        "<#{Rails.configuration.x.app_base_url}/admin/analytics|View the analytics>"
      )
      expect(message).not_to include('Secret')
    end

    it 'pluralises' do
      expect(described_class.new(now: now).message(0)).to start_with('We have had 0 members actively')
      expect(described_class.new(now: now).message(42)).to start_with('We have had 42 members actively')
    end
  end

  describe '.run!' do
    it 'posts the count to the membership channel only' do
      visits('Frequent Person', 2.days, 9.days, 20.days)

      expect(described_class.run!(now: now)).to eq(1)

      expect(posts.size).to eq(1)
      expect(posts.first.last).to eq(channel)
      expect(posts.first.first).to include('We have had 1 member actively', '/admin/analytics|')
    end

    it 'uses the configured membership channel, and still posts when nobody qualifies' do
      SystemConfig.set('slack_channel_membership', 'C0123456789')

      expect(described_class.run!(now: now)).to eq(0)

      expect(posts.map(&:last)).to eq(['C0123456789'])
      expect(posts.first.first).to start_with('We have had 0 members actively')
    end

    it 'sends nothing to a member' do
      allow(Service::SlackConnector).to receive(:enque_message)
      ActionMailer::Base.deliveries.clear
      visits('Frequent Person', 2.days, 9.days, 20.days)

      described_class.run!(now: now)

      expect(Service::SlackConnector).not_to have_received(:enque_message)
      expect(ActionMailer::Base.deliveries).to be_empty
    end
  end

  describe '.report_day?' do
    it 'is Wednesday in Eastern time, not UTC' do
      expect(described_class.report_day?(Time.utc(2026, 12, 2, 11))).to be(true)
      expect(described_class.report_day?(Time.utc(2026, 12, 3, 2))).to be(true)
      expect(described_class.report_day?(Time.utc(2026, 12, 2, 3))).to be(false)
      expect(described_class.report_day?(Time.utc(2026, 12, 1, 11))).to be(false)
    end
  end
end
