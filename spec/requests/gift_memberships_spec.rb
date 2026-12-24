require 'rails_helper'

RSpec.describe 'Gift certificate renewals', type: :request do
  let(:admin) { create(:member, :admin) }
  let(:member) { create(:member, expirationTime: 1.month.from_now.to_i * 1000) }

  def redeem(reference, recipient = member, **attributes)
    put "/api/admin/members/#{recipient.id}", params: {
      renew: 3, renewalReason: 'gift_certificate', renewalReasonDescription: reference
    }.merge(attributes), as: :json
  end

  it 'requires privileged staff' do
    redeem('test')
    expect(response.status).to eq(401)
    sign_in member
    redeem('test')
    expect(response.status).to eq(403)
  end

  it 'requires an alphanumeric reference and a supported term without other edits' do
    sign_in admin
    [nil, 123, '', 'a b', 'A-', 'x' * 65].each do |value|
      redeem(value)
      expect(response.status).to eq(422)
    end
    [{ renew: 2 }, { expirationTime: 123 }, { status: 'activeMember' }].each do |attributes|
      redeem('test', **attributes)
      expect(response.status).to eq(422)
    end
    expect(GiftRedemption.count).to eq(0)
  end

  context 'with a replica set', requires_transactions: true do
    before { sign_in admin }

    it 'serializes concurrent claims across members without forbidding distinct full references' do
      people = [member, create(:member)]
      actor = admin
      race = lambda do |references|
        ready = Queue.new
        go = Queue.new
        threads = references.each_with_index.map do |ref, index|
          Thread.new do
            ready << true
            go.pop
            GiftMembership.redeem!(people[index].id, actor: actor, attributes: { renew: 1 }, reference: ref)
            :saved
          rescue Error::UnprocessableEntity => e
            e.message
          end
        end
        threads.each { ready.pop }
        threads.each { go << true }
        threads.map(&:value)
      end
      expect(race.call(%w[abcde PAYABCDE])).to contain_exactly(:saved, /already been redeemed/)
      expect(race.call(%w[ONE12345 TWO12345])).to eq([:saved, :saved])
      expect(GiftRedemption.count).to eq(3)
    end

    it 'combines scoped processor and gift history with zero-dollar filters and a shared limit' do
      member.set(customer_id: 'processor')
      redeem('short')
      redeem('different', create(:member))
      allow_any_instance_of(Service::BraintreeGateway).to receive(:connect_gateway).and_return(double)
      payment = build(:credit_card_transaction, id: 'short', created_at: 1.day.ago)
      allow(BraintreeService::Transaction).to receive(:get_transactions).and_return([payment])
      get '/api/admin/billing/transactions', params: { memberId: member.id.to_s }
      expect(response.parsed_body.map { |r| r['id'] }).to eq(%w[GIFT-SHORT short])
      expect(response.headers['total-items']).to eq(2)
      get '/api/admin/billing/transactions', params: { customerId: 'processor', limit: 1 }
      expect(response.parsed_body.pluck('id')).to eq(['GIFT-SHORT'])
      get '/api/admin/billing/transactions', params: { minAmount: 1 }
      expect(response.parsed_body.pluck('id')).to eq(['short'])
      get '/api/admin/billing/transactions', params: { transactionStatus: ['Redeemed'] }
      expect(response.parsed_body).to eq([])
      get '/api/admin/billing/transactions', params: { transactionStatus: ['Held'], memberId: member.id.to_s }
      expect(response.parsed_body.pluck('id')).to eq(['GIFT-SHORT'])
      get '/api/admin/billing/transactions', params: { transactionStatus: ['held'], endDate: 1.day.ago.httpdate }
      expect(response.parsed_body).to be_empty
      get '/api/admin/billing/transactions', params: { transactionStatus: %w[Held Settled], memberId: member.id.to_s }
      expect(response.parsed_body.pluck('id')).to eq(%w[GIFT-SHORT short])
    end

    it 'never shows another member’s gifts when a processor customer ID is absent' do
      other = create(:member)
      redeem('first')
      redeem('second', other)
      create(:permission, member: member, name: :billing, enabled: true)
      allow_any_instance_of(Service::BraintreeGateway).to receive(:connect_gateway).and_return(double)
      expect(BraintreeService::Transaction).not_to receive(:get_transactions)
      get '/api/admin/billing/transactions', params: { memberId: member.id.to_s }
      expect(response.parsed_body.pluck('id')).to eq(['GIFT-FIRST'])
      sign_in member
      get '/api/billing/transactions', params: { memberId: other.id.to_s }
      expect(response.parsed_body.pluck('id')).to eq(['GIFT-FIRST'])
    end

    it 'rebuilds credits after a lapse without restoring or double-resetting previous months' do
      member.set(expirationTime: 11.days.ago.to_i * 1000, continuous_paid_membership_balance: 5.to_d)
      Card.collection.insert_one(uid: 'AA03', member_id: member.id)
      redeem('ABC')
      expect(member.reload.continuous_paid_membership_months).to eq(3)
      expect(MembershipPaidHistory.new(member.attributes, cutoff: Time.current).analyze.balance).to eq(3)
    end

    it 'applies the term and credit once and records the transaction in the audit' do
      Card.collection.insert_one(uid: 'AA01', member_id: member.id)
      previous = member.expirationTime
      redeem('pay7ab123')
      expect(response.status).to eq(200), response.body
      expect(member.reload.expirationTime).to eq(Time.at(previous / 1000).advance(months: 3).to_i * 1000)
      expect(member.expiration_reason).to eq('gift_certificate')
      expect(member.continuous_paid_membership_months).to eq(3)
      gift = GiftRedemption.find('GIFT-PAY7AB123')
      expect(gift.amount).to eq(0)
      expect(gift.applied_at).to be_present
      get '/api/members', params: { fobReason: 'gift_certificate' }
      expect(response.parsed_body.pluck('id')).to eq([member.id.to_s])
      audit = AuditLog.find_by(event_type: 'membership_expiration_changed')
      expect(audit.after_snapshot['transaction_id']).to eq('GIFT-PAY7AB123')
      expect(audit.slack_message).not_to include('PAY7AB123')
      redeem('PAY7AB123')
      expect(response.status).to eq(422)
      expect(member.reload.continuous_paid_membership_months).to eq(3)
    end

    it 'holds a board renewal until the first fob, reserving the reference immediately' do
      sign_in create(:member, role: 'board_member')
      member.set(status: 'inactive', expirationTime: nil)
      redeem('001ab')
      expect(response.status).to eq(200), response.body
      expect(member.reload.status).to eq('activeMember')
      expect(member.expirationTime).to be_nil
      expect(member.continuous_paid_membership_months).to eq(0)
      expect(GiftRedemption.held.count).to eq(1)
      redeem('LONG001AB', create(:member))
      expect(response.status).to eq(422)

      post "/api/admin/members/#{member.id}/soft_delete", as: :json
      expect(response.status).to eq(422)
      expect(response.parsed_body['message']).to include('held gift certificate')
      expect(member.reload.merged_at).to be_nil

      CardManagement.assign!({ uid: '00AA22', member_id: member.id }, admin)
      GiftMembership.release_held!(member.id)
      expect(GiftRedemption.held.count).to eq(0)
      expect(member.reload.continuous_paid_membership_months).to eq(3)
      expect(member.expirationTime).to be_present
    end

    it 'applies the gift once when first fob assignment races with redemption' do
      recipient, actor = member, admin
      start = Queue.new
      actions = [
        -> { CardManagement.assign!({ uid: '0012AA', member_id: recipient.id }, actor) },
        -> { GiftMembership.redeem!(recipient.id, actor: actor, attributes: { renew: 1 }, reference: 'RACE') }
      ]
      threads = actions.map { |action| Thread.new { start.pop; action.call } }
      threads.each { start << true }
      threads.each(&:value)
      expect(GiftRedemption.held.count).to eq(0)
      expect(recipient.reload.continuous_paid_membership_months).to eq(1)
      expect(MembershipPaidCreditEntry.where(source_key: 'gift:GIFT-RACE').count).to eq(1)
    end

    it 'keeps a failed release reserved for retry and rechecks household membership' do
      redeem('HOLD1')
      member.set(groupName: member.id.to_s)
      Card.collection.insert_one(uid: 'AA09', member_id: member.id)
      GiftMembership.release_held!(member.id)
      expect(GiftRedemption.held.first.hold_reason).to eq(GiftMembership::HOUSEHOLD_ERROR)
      member.set(groupName: nil)
      allow(Service::AuditLogger).to receive(:log).and_return(nil)
      GiftMembership.release_held!(member.id)
      expect(GiftRedemption.held.first.hold_reason).to include('retry')
      expect(member.reload.continuous_paid_membership_months).to eq(0)
      redeem('hold1')
      expect(response.status).to eq(422)
      allow(Service::AuditLogger).to receive(:log).and_call_original
      2.times { GiftMembership.release_held!(member.id.to_s) }
      expect(GiftRedemption.first.hold_reason).to be_nil
      expect(member.reload.continuous_paid_membership_months).to eq(3)
    end

    it 'observes existing payment rules for nonmembers, suspension and revocation' do
      %w[nonMember suspended revoked].each_with_index do |status, index|
        recipient = create(:member, status: status)
        Card.collection.insert_one(uid: "AA1#{index}", member_id: recipient.id)
        redeem("STATUS#{index}", recipient)
        expect(response.status).to eq(200), response.body
        expect(recipient.reload.status).to eq(status == 'nonMember' ? 'activeMember' : status)
        expect(recipient.continuous_paid_membership_months).to eq(status == 'revoked' ? 0 : 3)
      end
    end

    it 'permits distinct long references with the same suffix, and short and maximum length references' do
      %w[Pay7Ab123 cert9AB123 1].push('Z' * 64).each do |id|
        redeem(id)
        expect(response.status).to eq(200), response.body
      end
      redeem('ab123', create(:member))
      expect(response.status).to eq(422)
      expect(response.body).to include('already been redeemed')
      expect(GiftRedemption.count).to eq(4)
    end

    it 'blocks primary and secondary household members without consuming the reference' do
      primary = create(:member)
      primary.set(groupName: primary.id.to_s)
      member.set(groupName: primary.id.to_s)
      [primary, member].each do |recipient|
        redeem('ABC', recipient)
        expect(response.status).to eq(422)
      end
      expect(GiftRedemption.count).to eq(0)
    end

    it 'rolls back the renewal, ledger and reference if the audit fails' do
      Card.collection.insert_one(uid: 'AA02', member_id: member.id)
      previous = member.expirationTime
      allow(Service::AuditLogger).to receive(:log).and_return(nil)
      redeem('ABC')
      expect(response.status).to eq(422)
      expect(member.reload.expirationTime).to eq(previous)
      expect(MembershipPaidCreditEntry.where(member_id: member.id).count).to eq(0)
      expect(GiftRedemption.count).to eq(0)
    end
  end
end
