require 'rails_helper'

RSpec.describe Service::WeeklyMembershipReport do
  # A Saturday, 11:00 UTC (the scheduled time).
  let(:now) { Time.utc(2026, 11, 28, 11, 0, 0) }
  let(:open_channel) { Service::SlackConnector.membership_channel }
  let(:staff_channel) { Service::SlackConnector.members_relations_channel }
  let(:posts) { [] }

  around { |example| travel_to(now) { example.run } }

  before do
    allow(Service::SlackConnector).to receive(:send_slack_message) { |message, destination| posts << [message, destination] }
    allow(Service::SlackConnector).to receive(:enque_message)
    allow(Service::ErrorReporter).to receive(:notify)
  end

  def ms(offset)
    (now + offset).to_i * 1000
  end

  def person(firstname, expires:, **attributes)
    create(:member, firstname: firstname, lastname: 'Testperson', expirationTime: expires && ms(expires),
                    startDate: now - 2.years, **attributes)
  end

  def earned(member, status: 'active')
    document = { member_id: member.id }
    document[:status] = status if status
    EarnedMembership.collection.insert_one(document)
  end

  def household(primary_name, secondary_name, expires:, **group_attributes)
    primary = person(primary_name, expires: expires)
    group = create(:group, member: primary, groupRep: primary.fullname, groupName: primary.id.to_s,
                           expiry: ms(expires), **group_attributes)
    secondary = person(secondary_name, expires: expires)
    Member.collection.update_many({ _id: { '$in' => [primary.id, secondary.id] } }, { '$set' => { groupName: primary.id } })
    [primary, secondary, group]
  end

  def messages_to(channel)
    posts.select { |_, destination| destination == channel }.map(&:first)
  end

  def text(channel = nil)
    messages = channel ? messages_to(channel) : posts.map(&:first)
    messages.flat_map { |message| message.map { |block| block[:text][:text] } }.join("\n")
  end

  # The lines under one section title, or nil when the section is absent.
  def section(title)
    blocks = posts.flat_map { |message, _| message.drop(1).map { |block| block[:text][:text] } }
    sections = blocks.join("\n").split(/^(?=\*)/)
    sections.find { |block| block.start_with?("*#{title}") }&.strip&.split("\n")
  end

  def titles(channel)
    text(channel).scan(/^\*([^*(]+?)(?: \(\d+\))?\*$/).flatten
  end

  def link(member)
    "<#{Rails.configuration.x.app_base_url}/members/#{member.id}|#{member.fullname}>"
  end

  def rental(member, number, expires:, **attributes)
    create(:rental, member: member, number: number, expiration: expires && ms(expires), **attributes)
  end

  def run
    described_class.run!(now: now)
  end

  describe 'the two posts' do
    before do
      person('Renewing', expires: 5.days)
      person('Lapsed', expires: -5.days)
      renter = person('Renter', expires: 60.days)
      rental(renter, 'upcoming-1', expires: 4.days)
      rental(renter, 'past-1', expires: -2.days)
    end

    it 'sends renewals to the membership channel and everything else to Members Relations' do
      ActionMailer::Base.deliveries.clear

      expect(run).to eq(2)

      expect(posts.map(&:last)).to eq([open_channel, staff_channel])
      expect(posts.map { |message, _| message.first[:text][:text] }).to eq(['Renewal Reminders', 'Weekly Membership Report'])
      expect(titles(open_channel)).to eq(['Renewals due in the next 14 days', 'Rental renewals due in the next 14 days'])
      expect(titles(staff_channel)).to eq(['Expired in the last 14 days', 'Totals', 'Rentals past expiration'])
      expect(Service::SlackConnector).not_to have_received(:enque_message)
      expect(ActionMailer::Base.deliveries).to be_empty
    end

    it 'puts only names, rentals and dates in the open channel' do
      run

      lines = text(open_channel).lines.map(&:strip).grep(/^•/)
      expect(lines).to all(match(/\A• <[^|>]+\|[^>]+> - (rental \S+ - )?[A-Z][a-z]+ \d{1,2}, \d{4}\z/))
      expect(text(open_channel)).not_to match(/subscri|expired|status|past|total|active|prepaid/i)
      expect(text(open_channel)).not_to include('Lapsed', 'past-1')
    end

    it 'uses the configured membership channel' do
      SystemConfig.set('slack_channel_membership', 'C0123456789')

      run

      expect(posts.map(&:last)).to eq(['C0123456789', staff_channel])
    end

    it 'defaults the membership channel to membership, also when the setting is blank' do
      expect(open_channel).to eq('membership')
      SystemConfig.set('slack_channel_membership', '')
      expect(Service::SlackConnector.membership_channel).to eq('membership')
    end

    { 'membership' => 'members_relations', 'members_relations' => 'membership' }.each do |broken, working|
      it "still posts to #{working} when #{broken} refuses the post, then fails" do
        allow(Service::SlackConnector).to receive(:send_slack_message) do |message, destination|
          raise Slack::Web::Api::Errors::NotInChannel, 'not_in_channel' if destination == broken

          posts << [message, destination]
        end

        expect { run }.to raise_error(described_class::DeliveryError, /#{broken}: not_in_channel/)

        expect(posts.map(&:last)).to eq([working])
      end
    end

    it 'still posts to Members Relations when the renewal list cannot be built' do
      allow_any_instance_of(described_class).to receive(:renewal_messages).and_raise('query failed')

      expect { run }.to raise_error(described_class::DeliveryError, /query failed/)

      expect(posts.map(&:last)).to eq([staff_channel])
    end
  end

  it 'posts nothing when there is nothing to show' do
    expect(run).to eq(0)
    expect(posts).to be_empty
  end

  it 'posts nothing to the membership channel when nothing is due for renewal' do
    person('Lapsed', expires: -5.days)

    expect(run).to eq(1)

    expect(posts.map(&:last)).to eq([staff_channel])
  end

  describe 'renewals due' do
    it 'lists active members expiring within 14 days that nothing renews, soonest first, linked to their profile' do
      later = person('Later', expires: 13.days)
      soon = person('Soon', expires: 2.days, status: 'pending')
      suspended_earned = person('Formerearner', expires: 10.days)
      earned(suspended_earned, status: 'suspended')

      run

      expect(section('Renewals due in the next 14 days (3)')).to eq([
        '*Renewals due in the next 14 days (3)*',
        "• #{link(soon)} - November 30, 2026",
        "• #{link(suspended_earned)} - December 8, 2026",
        "• #{link(later)} - December 11, 2026"
      ])
      expect(text(open_channel)).to include(link(soon))
    end

    it 'leaves out subscribers, earned members, other statuses, later dates, merged and the Landlord Fob record' do
      person('Subflag', expires: 3.days, subscription: true)
      person('Subid', expires: 3.days, subscription_id: 'sub-test-1')
      earned(person('Earner', expires: 3.days))
      earned(person('Legacyearner', expires: 3.days), status: nil)
      person('Toofar', expires: 20.days)
      person('Inactive', expires: 3.days, status: 'inactive')
      person('Nonmember', expires: 3.days, status: 'nonMember')
      person('Revoked', expires: 3.days, status: 'revoked')
      person('Suspended', expires: 3.days, status: 'suspended')
      person('Merged', expires: 3.days, merged_at: now - 1.day)
      create(:member, firstname: 'Landlord', lastname: 'Fob', expirationTime: ms(3.days))
      person('Noexpiry', expires: nil)

      run

      expect(section('Renewals due')).to be_nil
      expect(messages_to(open_channel)).to be_empty
    end

    it 'treats both members of a household with a subscription as subscribed' do
      household('Primarysub', 'Secondarysub', expires: 3.days, subscription_id: 'sub-test-house')
      primary, secondary, = household('Primarypaid', 'Secondarypaid', expires: 4.days)

      run

      expect(section('Renewals due in the next 14 days (2)').join("\n"))
        .to include(link(primary), link(secondary))
      expect(text(open_channel)).not_to include('Primarysub', 'Secondarysub')
    end
  end

  describe 'expired recently' do
    it 'keeps every lapsed status and marks whether a subscription should have renewed it' do
      active = person('Stillactive', expires: -13.days)
      pending = person('Pending', expires: -9.days, status: 'pending')
      left = person('Left', expires: -6.days, status: 'inactive')
      never = person('Nonmember', expires: -4.days, status: 'nonMember')
      billed = person('Billed', expires: -1.day, subscription_id: 'sub-test-2')

      run

      expect(section('Expired in the last 14 days (5)')).to eq([
        '*Expired in the last 14 days (5)*',
        "• #{link(active)} - membership expired November 15, 2026 - no subscription",
        "• #{link(pending)} - membership expired November 19, 2026 - no subscription",
        "• #{link(left)} - membership expired November 22, 2026 - no subscription",
        "• #{link(never)} - membership expired November 24, 2026 - no subscription",
        "• #{link(billed)} - membership expired November 27, 2026 - subscription (check payment)"
      ])
      expect(text).not_to include('key expired')
      expect(messages_to(open_channel)).to be_empty
    end

    it 'marks a household secondary covered by the household subscription' do
      _, secondary, = household('Housepayer', 'Housesecond', expires: -2.days, subscription: true)

      run

      expect(section('Expired in the last 14 days (2)').grep(/#{secondary.fullname}/).first)
        .to end_with('subscription (check payment)')
    end

    it 'leaves out revoked, suspended, merged, older, future and Landlord Fob records' do
      person('Revoked', expires: -3.days, status: 'revoked')
      person('Suspended', expires: -3.days, status: 'suspended')
      person('Merged', expires: -3.days, merged_at: now - 1.day)
      person('Longgone', expires: -15.days)
      person('Current', expires: 40.days)
      create(:member, firstname: 'Landlord', lastname: 'Fob', expirationTime: ms(-3.days))

      run

      expect(section('Expired in the last 14 days')).to be_nil
    end
  end

  describe 'totals' do
    it 'agrees with the admin dashboard and shows what the three groups leave out' do
      person('Monthly', expires: 5.days, subscription_id: 'sub-test-3')
      person('Annual', expires: 200.days)
      person('Renewing', expires: 5.days)
      earned(person('Earner', expires: 5.days))
      person('Newcomer', expires: 25.days).set(startDate: now - 3.days)
      person('Lost', expires: -20.days, status: 'inactive')

      counts = Service::Analytics::Members.summary_counts(now: now)
      run

      expect(counts).to include(total_members: 5, subscribed_members: 1, new_members: 1, lost_members: 1)
      expect(section('Totals')).to eq([
        '*Totals*',
        'Active members: 5',
        'On subscription: 1',
        'Renewing soon: 1',
        'Prepaid (no subscription, more than 14 days left): 2',
        'Not in the three groups above: 1 (earned or household memberships expiring within 14 days)',
        'Past month: 1 gained, 1 lost'
      ])
      expect(text(open_channel)).not_to include('Active members')
    end

    it 'omits the leftover line when the three groups add up' do
      person('Annual', expires: 200.days)

      run

      expect(section('Totals').join("\n")).not_to include('Not in the three groups')
      expect(posts.map(&:last)).to eq([staff_channel])
    end
  end

  describe 'rentals' do
    let(:renter) { person('Renter', expires: 200.days) }

    it 'lists upcoming non-subscription rentals for renewal and past ones for staff' do
      rental(renter, 'shelf-1', expires: -40.days)
      rental(renter, 'shelf-2', expires: -3.days, subscription_id: 'sub-test-rental')
      rental(renter, 'shelf-3', expires: 6.days)

      run

      expect(section('Rental renewals due in the next 14 days (1)')).to eq([
        '*Rental renewals due in the next 14 days (1)*',
        "• #{link(renter)} - rental shelf-3 - December 4, 2026"
      ])
      expect(section('Rentals past expiration (2)')).to eq([
        '*Rentals past expiration (2)*',
        "• #{link(renter)} - rental shelf-1 expired October 19, 2026",
        "• #{link(renter)} - rental shelf-2 expired November 25, 2026 - subscription issue"
      ])
      expect(text(open_channel)).to include('shelf-3')
      expect(text(open_channel)).not_to include('shelf-1', 'shelf-2')
      expect(text(staff_channel)).not_to include('shelf-3')
    end

    # The payment flow records a rental subscription as Rental#subscription_id and nothing else.
    it 'does not ask to renew a rental whose subscription was recorded by the payment flow' do
      subscribed = rental(renter, 'paid-by-subscription', expires: 6.days)
      invoice = create(:invoice, member: renter, resource_class: 'rental', resource_id: subscribed.id.to_s, plan_id: 'rental-plan')
      transaction = double(id: 'txn-test-1', amount: '10.00')
      allow(BraintreeService::Subscription).to receive(:create)
        .and_return(double(id: 'sub-test-rental', transactions: [transaction]))
      allow(BillingMailer).to receive_message_chain(:new_subscription, :deliver_later)
      allow(BillingMailer).to receive_message_chain(:receipt, :deliver_later)
      allow(BraintreeService::Transaction).to receive(:enque_message)
      allow(BraintreeService::Transaction).to receive(:normalize).and_return(transaction)

      BraintreeService::Transaction.submit_invoice_for_settlement(double('gateway'), invoice)
      run

      expect(subscribed.reload.subscription_id).to eq('sub-test-rental')
      expect(section('Rental renewals')).to be_nil
      expect(text).not_to include('paid-by-subscription')
    end

    it 'omits the rental renewal section when every upcoming rental has a subscription' do
      person('Renewing', expires: 5.days)
      rental(renter, 'renews', expires: 6.days, subscription_id: 'sub-test-rental')

      run

      expect(titles(open_channel)).to eq(['Renewals due in the next 14 days'])
    end

    it 'posts rental renewals alone when no membership is due' do
      rental(renter, 'lonely', expires: 6.days)

      run

      expect(titles(open_channel)).to eq(['Rental renewals due in the next 14 days'])
    end

    it 'leaves out later rentals and every status but active' do
      rental(renter, 'later', expires: 30.days)
      (Rental::STATUSES - ['active']).each do |status|
        rental(renter, "was-#{status}", expires: -3.days, status: status)
        rental(renter, "will-#{status}", expires: 3.days, status: status)
      end
      rental(renter, 'open-ended', expires: nil)

      run

      expect(section('Rental renewals')).to be_nil
      expect(section('Rentals past expiration')).to be_nil
    end

    it 'skips and reports a rental whose member no longer exists, and keeps the rest' do
      orphan = rental(renter, 'orphan', expires: -3.days)
      Rental.collection.update_one({ _id: orphan.id }, { '$set' => { member_id: BSON::ObjectId.new } })
      rental(renter, 'kept', expires: -3.days)

      run

      expect(section('Rentals past expiration (1)').join("\n")).to include('rental kept')
      expect(text).not_to include('orphan')
      expect(Service::ErrorReporter).to have_received(:notify)
        .with(a_string_including('rental has no member'), context: { rental_id: orphan.id.to_s })
    end

    it 'skips and reports a record that cannot be rendered' do
      broken = rental(renter, 'broken', expires: -3.days)
      rental(renter, 'kept', expires: -3.days)
      allow_any_instance_of(described_class).to receive(:escape).and_wrap_original do |original, value|
        raise ArgumentError, 'unreadable' if value == 'broken'

        original.call(value)
      end

      run

      expect(section('Rentals past expiration (1)').join("\n")).to include('rental kept')
      expect(Service::ErrorReporter).to have_received(:notify)
        .with(a_string_including('unreadable'), context: { rental_id: broken.id.to_s })
    end

    it 'leaves out the Landlord Fob record without reporting it' do
      landlord = create(:member, firstname: 'Landlord', lastname: 'Fob')
      rental(landlord, 'landlord-space', expires: -3.days)
      rental(landlord, 'landlord-next', expires: 3.days)

      run

      expect(section('Rental')).to be_nil
      expect(Service::ErrorReporter).not_to have_received(:notify)
    end
  end

  it 'escapes characters Slack treats as markup' do
    member = person('Amp', expires: 3.days)
    Member.collection.update_one({ _id: member.id }, { '$set' => { lastname: 'A & <B>' } })

    run

    expect(text(open_channel)).to include('|Amp A &amp; &lt;B&gt;>')
  end

  it 'changes no records, even a household member whose expiration is out of step' do
    _, secondary, group = household('Syncprimary', 'Syncsecondary', expires: 3.days)
    Group.collection.update_one({ _id: group.id }, { '$set' => { expiry: ms(60.days) } })
    before = Member.collection.find(_id: secondary.id).first

    run

    expect(Member.collection.find(_id: secondary.id).first).to eq(before)
  end

  describe 'long lists' do
    before do
      documents = (1..150).map do |index|
        { firstname: 'Bulk', lastname: format('Member%03d', index), status: 'activeMember',
          expirationTime: ms(3.days) + index * 1000, startDate: now - 2.years, email: "bulk#{index}@example.com" }
      end
      Member.collection.insert_many(documents)
    end

    def listed
      text(open_channel).scan(/Bulk Member\d{3}/)
    end

    it 'splits a section between lines to stay within Slack\'s limit' do
      run

      expect(messages_to(open_channel).size).to eq(1)
      blocks = messages_to(open_channel).first
      expect(blocks.count { |block| block[:text][:text].include?('Bulk Member') }).to be > 1
      expect(blocks.map { |block| block[:text][:text].length }.max).to be <= 3_000
      expect(listed.size).to eq(150)
      expect(listed.uniq.size).to eq(150)
      expect(text(open_channel)).to include('*Renewals due in the next 14 days (150)*')
    end

    it 'continues in another message when one would be too large, losing no line' do
      stub_const("#{described_class}::MESSAGE_LIMIT", 6_000)

      run

      renewal_messages = messages_to(open_channel)
      expect(renewal_messages.size).to be > 1
      expect(renewal_messages.map { |message| message.first[:text][:text] }.uniq)
        .to eq(['Renewal Reminders', 'Renewal Reminders (continued)'])
      renewal_messages.each do |message|
        expect(message.sum { |block| block[:text][:text].length }).to be <= 6_000
      end
      expect(listed.uniq.size).to eq(150)
    end

    it 'never puts more blocks in a message than Slack allows' do
      stub_const("#{described_class}::BLOCK_LIMIT", 2)

      run

      expect(posts.map { |message, _| message.size }).to all(be <= 2)
      expect(listed.uniq.size).to eq(150)
    end
  end

  describe '.report_day?' do
    it 'is Saturday in Eastern time, not UTC' do
      expect(described_class.report_day?(Time.utc(2026, 11, 28, 11))).to be(true)
      expect(described_class.report_day?(Time.utc(2026, 11, 29, 2))).to be(true)
      expect(described_class.report_day?(Time.utc(2026, 11, 28, 3))).to be(false)
      expect(described_class.report_day?(Time.utc(2026, 11, 27, 11))).to be(false)
    end
  end
end
