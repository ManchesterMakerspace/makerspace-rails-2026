require 'rails_helper'

RSpec.describe 'Portal gift certificates', type: :request do
  include PortalGiftHelpers
  let(:buyer) { create(:member, customer_id: 'gift-buyer', status: 'inactive') }
  let(:staff) { create(:member, :admin) }
  let(:recipient) { create(:member, status: 'pending', expirationTime: nil) }
  let(:base) { '/api/billing/gift_certificates' }
  let(:admin) { '/api/admin/billing/gift_certificates' }
  let(:claim) { { memberId: recipient.id.to_s, code: GiftCertificates::Code.reveal(gift), requestId: SecureRandom.uuid } }
  let(:gift) { buy_gift(buyer) }

  before do
    enable_portal_gifts
    buyer.update_permissions(billing: true)
    buyer.reload
    create(:invoice_option, plan_id: 'membership-one-month-recurring', quantity: 1, amount: 65)
  end

  it 'preserves leading zeros, validates the checksum and rejects non-ASCII input' do
    allow(SecureRandom).to receive(:random_number).with(10**13).and_return(1)
    code = GiftCertificates::Code.generate
    expect(code).to eq('00000000000018')
    expect(GiftCertificates::Code.valid?(code)).to be(true)
    [nil, 123, code.succ, code[1..], '１２３４５６７８９０１２３４'].each do |invalid|
      expect(GiftCertificates::Code.valid?(invalid)).to be(false)
    end
  end

  it 'requires authentication and restricts staff access and purchases' do
    get base
    expect(response.status).to eq(401)
    sign_in buyer
    get admin
    expect(response.status).to eq(403)
    get "#{base}/options", params: { memberId: staff.id.to_s }
    expect(response.status).to eq(403)
    buyer.set(status: 'revoked')
    post base, params: purchase_args, as: :json
    expect(response.status).to eq(401) # Devise rejects a revoked session
    expect(GiftCertificate.count).to eq(0)
  end

  it 'rejects a stale price or invalid Luhn input before creating a payment' do
    sign_in buyer
    post base, params: purchase_args.merge(priceVersion: 'old'), as: :json
    expect(response.status).to eq(409)
    post "#{base}/redeem", params: { memberId: buyer.id.to_s, code: '00000000000001', requestId: SecureRandom.uuid }, as: :json
    expect(response.status).to eq(422)
    expect(GiftCertificate.count).to eq(0)
    expect(AuditLog.where(event_type: 'gift_certificate_redemption_failed').count).to eq(1)
  end

  it 'fails closed before charging if required unique indexes are missing' do
    collection = GiftCertificate.collection
    allow(GiftCertificate).to receive(:collection).and_return(collection)
    allow(collection).to receive(:indexes).and_return([])
    expect(gateway.transaction).not_to receive(:sale)
    sign_in buyer
    post base, params: purchase_args, as: :json
    expect(response.status).to eq(422)
    expect(GiftCertificate.count).to eq(0)
  end

  it 'refuses another customer’s method and a buyer without billing permission' do
    sign_in buyer
    expect(gateway.transaction).not_to receive(:sale)
    allow(BraintreeService::PaymentMethod).to receive(:find_payment_method_for_customer)
      .with(gateway, 'foreign', buyer.customer_id).and_raise(Error::Forbidden.new)
    post base, params: purchase_args.merge(paymentMethodId: 'foreign'), as: :json
    expect(response.status).to eq(403)
    buyer.update_permissions(billing: false)
    post base, params: purchase_args, as: :json
    expect(response.status).to eq(403)
    expect(GiftCertificate.count).to eq(0)
    expect(AuditLog.where(event_type: 'gift_certificate_purchase_failed').count).to eq(2)
  end

  it 'counts only my purchases across pages and orders by the date shown, then certificate number' do
    sign_in buyer
    get base
    expect(response.status).to eq(200)
    expect(response.parsed_body).to eq([])
    expect(response.headers['Gift-Status-Counts']).to eq('{}')
    expect(response.headers['Total-Items']).to eq('0')

    now = Time.current
    rows = [
      { _id: 1001, status: 'redeemed', purchased_at: now, created_at: now - 3.hours },
      { _id: 1002, status: 'failed', purchased_at: nil, created_at: now - 1.hour },
      { _id: 1003, status: 'pending', created_at: now },
      { _id: 1004, status: 'redeemed', purchased_at: now - 2.hours, created_at: now - 2.hours },
      { _id: 1005, status: 'outstanding', purchaser_id: staff.id, created_at: now + 1.hour }
    ]
    GiftCertificate.collection.insert_many(rows.map do |row|
      { purchaser_id: buyer.id, invoice_id: BSON::ObjectId.new, purchase_request_id: SecureRandom.uuid,
        code_digest: SecureRandom.uuid, amount_cents: 6500, months: 1 }.merge(row)
    end)

    [[1003, 1001], [1002, 1004]].each_with_index do |ids, page|
      get base, params: { page: page + 1, perPage: 2, purchaserId: staff.id }
      expect(response.status).to eq(200)
      expect(response.parsed_body.pluck('id')).to eq(ids)
      expect(response.headers['Total-Items']).to eq('4')
      expect(JSON.parse(response.headers.fetch('Gift-Status-Counts'))).to eq('pending' => 1, 'failed' => 1, 'redeemed' => 2)
    end
  end

  it 'keeps the staff list and its available count separate when no certificates match' do
    sign_in staff
    get admin
    expect(response.status).to eq(200)
    expect(response.parsed_body).to eq([])
    expect(response.headers['Total-Items']).to eq('0')
    expect(response.headers['Available-Items']).to eq('0')
    expect(response.headers['Gift-Status-Counts']).to be_nil
  end

  context 'maintenance settings' do
    before { SystemConfig.in(key: SystemConfig::GIFT_CERTIFICATE_FLAGS).delete_all }

    it 'defaults both off and refuses direct requests without charging, looking up a code or issuing a credit' do
      sign_in buyer
      get "#{base}/options"
      expect(response.parsed_body).to include('canPurchase' => false, 'options' => [],
        'canRedeem' => false, 'redemptionEnabled' => false)
      expect(gateway.transaction).not_to receive(:sale)
      post base, params: purchase_args, as: :json
      expect(response.status).to eq(403)
      expect(GiftCertificates::Code).not_to receive(:digest)
      post "#{base}/redeem", params: { memberId: buyer.id.to_s, code: '00000000000018', requestId: SecureRandom.uuid }, as: :json
      expect(response.status).to eq(403)
      expect(GiftCertificate.count + Invoice.count + GiftRedemption.count).to eq(0)
      expect(AuditLog.pluck(:event_type)).to include('gift_certificate_purchase_failed', 'gift_certificate_redemption_failed')
    end

    it 'changes either permission independently, including for resource managers' do
      buyer.set(role: 'resource_manager')
      sign_in buyer
      SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED, true)
      get "#{base}/options"
      expect(response.parsed_body).to include('canPurchase' => true, 'canRedeem' => false)
      SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED, false)
      SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED, true)
      get "#{base}/options"
      expect(response.parsed_body).to include('canPurchase' => false, 'canRedeem' => true)
      get "#{base}/options", params: { memberId: recipient.id.to_s }
      expect(response.status).to eq(403)
    end

    %w[admin board_member].each do |role|
      it "allows #{role} self-service without bypassing the deployment limits", requires_transactions: true do
        buyer.set(role: role)
        sign_in buyer
        get "#{base}/options"
        expect(response.parsed_body).to include('canPurchase' => true, 'canRedeem' => true)
        post "#{base}/redeem", params: claim.merge(memberId: buyer.id.to_s), as: :json
        expect(response.status).to eq(200), response.body
        allow(ENV).to receive(:[]).with('GIFT_CERTIFICATE_SALES_PAUSED').and_return('true')
        post base, params: purchase_args, as: :json
        expect(response.status).to eq(403)
        allow(ENV).to receive(:[]).with('GIFT_CERTIFICATES_ENABLED').and_return('false')
        get "#{base}/options"
        expect(response.status).to eq(404)
      end
    end
  end

  context 'configuration readiness' do
    let(:status_path) { '/api/admin/system_configs/gift_certificate_readiness' }
    let(:flag_path) { '/api/admin/system_configs/update_flag' }

    def omit_index(model, fields)
      collection = model.collection
      remaining = collection.indexes.to_a.reject { |index| index['key'].keys == fields }
      allow(model).to receive(:collection).and_return(collection)
      allow(collection).to receive(:indexes).and_return(remaining)
    end

    it 'blocks only purchases for a missing invoice index and recovers without rewriting switches' do
      sign_in staff
      omit_index(GiftCertificate, %w[invoice_id])
      get status_path
      expect(response.status).to eq(200)
      expect(response.parsed_body['purchase']['blockers'].join).to include('invoice_id', 'db:gift_certificate_indexes')
      expect(response.parsed_body['redemption']['blockers']).to be_empty
      sign_in buyer
      get '/api/home'
      expect(response.parsed_body['giftCertificates']).to eq('canPurchase' => false, 'canRedeem' => true)
      expect(response.body).not_to include('invoice_id', 'GIFT_CERTIFICATE_', 'blockers')
      get "#{base}/options"
      expect(response.parsed_body).to include('canPurchase' => false, 'canRedeem' => true, 'options' => [])
      allow(GiftCertificate).to receive(:collection).and_call_original
      get '/api/home'
      expect(response.parsed_body['giftCertificates']).to eq('canPurchase' => true, 'canRedeem' => true)
    end

    it 'checks claim indexes before staff or member redemption and suppresses the signup option' do
      omit_index(GiftRedemption, %w[gift_certificate_id])
      sign_in staff
      get status_path
      expect(response.parsed_body['redemption']['blockers'].join).to include('gift_certificate_id')
      get '/api/home'
      expect(response.parsed_body.dig('giftCertificates', 'canRedeem')).to be(false)
      expect(GiftCertificates::Code).not_to receive(:digest)
      post "#{admin}/redeem", params: { memberId: recipient.id.to_s, code: '00000000000018', requestId: SecureRandom.uuid }, as: :json
      expect(response.status).to eq(422)
      sign_in buyer
      get "#{base}/options"
      expect(response.parsed_body).to include('canPurchase' => true, 'canRedeem' => false)
      get '/api/config'
      expect(response.parsed_body['gift_certificate_redemption_enabled']).to be(false)
      expect(response.body).not_to include('gift_certificate_id', 'blockers')
    end

    it 'distinguishes malformed encryption from missing lookup material without exposing either key' do
      sign_in staff
      key = 'GIFT_CERTIFICATE_ENCRYPTION_KEY'
      malformed = "#{key} is malformed. Expected exactly 32 bytes encoded as strict Base64."
      allow(ENV).to receive(:fetch).with(key).and_return('bad-key-material')
      get status_path
      expect(response.parsed_body['purchase']['blockers']).to eq([malformed])
      expect(response.parsed_body['redemption']['blockers']).to be_empty
      expect(response.body).not_to include('bad-key-material', ENV.fetch('GIFT_CERTIFICATE_LOOKUP_KEY'))
      put flag_path, params: { key: SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED, value: false }, as: :json
      expect(response.status).to eq(200)
      put flag_path, params: { key: SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED, value: 'true' }, as: :json
      expect(response.status).to eq(422)
      expect(response.parsed_body['error']).to eq(malformed)
      expect(SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED)).to be(false)
      allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_LOOKUP_KEY').and_raise(KeyError)
      get status_path
      missing = 'GIFT_CERTIFICATE_LOOKUP_KEY is missing.'
      expect(response.parsed_body.dig('purchase', 'blockers')).to contain_exactly(missing, malformed)
      expect(response.parsed_body.dig('redemption', 'blockers')).to eq([missing])
    end

    it 'reports an unset encryption key only for purchases' do
      sign_in staff
      allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_ENCRYPTION_KEY').and_raise(KeyError)
      get status_path
      expect(response.parsed_body.dig('purchase', 'blockers')).to eq(['GIFT_CERTIFICATE_ENCRYPTION_KEY is missing.'])
      expect(response.parsed_body.dig('redemption', 'blockers')).to be_empty
    end

    it 'treats a present but empty or incorrectly sized lookup key as malformed for both actions' do
      sign_in staff
      malformed = 'GIFT_CERTIFICATE_LOOKUP_KEY is malformed. Expected exactly 32 bytes encoded as strict Base64.'
      ['', Base64.strict_encode64('x' * 31)].each do |value|
        allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_LOOKUP_KEY').and_return(value)
        get status_path
        expect(response.parsed_body.dig('purchase', 'blockers')).to eq([malformed])
        expect(response.parsed_body.dig('redemption', 'blockers')).to eq([malformed])
      end
    end

    it 'offers a single priced term and reports effective defaults and overrides, even with both flags off' do
      allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_PLAN_3', anything).and_return('quarterly-gift')
      allow(ENV).to receive(:key?).and_call_original
      allow(ENV).to receive(:key?).with('GIFT_CERTIFICATE_PLAN_3').and_return(true)
      sign_in buyer
      get "#{base}/options"
      expect(response.parsed_body['options'].pluck('months')).to eq([1])
      sign_in staff
      get status_path
      expect(response.parsed_body['fullyConfigured']).to be(false)
      expect(response.parsed_body['purchase']['blockers']).to be_empty
      expect(response.parsed_body['plans'].last).to include('available' => false, 'value' => 'quarterly-gift')
      create(:invoice_option, plan_id: 'quarterly-gift', quantity: 3, amount: 190)
      SystemConfig::GIFT_CERTIFICATE_FLAGS.each { |key| SystemConfig.set(key, false) }
      get status_path
      expect(response.parsed_body).to include('fullyConfigured' => true)
      expect(response.parsed_body['plans'].first).to include('value' => 'membership-one-month-recurring', 'source' => 'default')
      expect(response.parsed_body['plans'].last).to include('source' => 'override', 'available' => true)
      staff.update_permissions(billing: true)
      get '/api/home'
      expect(response.parsed_body.dig('giftCertificates', 'canPurchase')).to be(true)
      sign_in buyer
      get '/api/home'
      expect(response.parsed_body['giftCertificates']).to eq('canPurchase' => false, 'canRedeem' => false)
    end

    it 'blocks only sales without a price or during a sales pause' do
      sign_in staff
      allow(GiftCertificates::Policy).to receive(:quote).and_return(nil)
      get status_path
      expect(response.parsed_body.dig('purchase', 'blockers').join).to include('price')
      expect(response.parsed_body.dig('redemption', 'blockers')).to be_empty
      allow(GiftCertificates::Policy).to receive(:quote).and_call_original
      allow(ENV).to receive(:[]).with('GIFT_CERTIFICATE_SALES_PAUSED').and_return('true')
      get status_path
      expect(response.parsed_body['salesPaused']).to be(true)
      expect(response.parsed_body.dig('purchase', 'enabled')).to be(true)
      expect(response.parsed_body.dig('purchase', 'blockers').join).to include('GIFT_CERTIFICATE_SALES_PAUSED')
      expect(response.parsed_body.dig('redemption', 'blockers')).to be_empty
    end

    it 'requires a configured HTTPS origin for production prints' do
      allow(Rails.env).to receive(:production?).and_return(true)
      allow(ENV).to receive(:[]).with('APP_DOMAIN').and_return(' ')
      allow(Rails.configuration.x).to receive(:app_base_url).and_return('https://localhost')
      expect(GiftCertificates::Printable.valid_origin?).to be(false)
      allow(ENV).to receive(:[]).with('APP_DOMAIN').and_return('portal.example.test')
      allow(Rails.configuration.x).to receive(:app_base_url).and_return('http://portal.example.test')
      expect(GiftCertificates::Printable.valid_origin?).to be(false)
      allow(Rails.configuration.x).to receive(:app_base_url).and_return('https://portal.example.test')
      expect(GiftCertificates::Printable.valid_origin?).to be(true)
    end

    it 'keeps independent payment and link problems out of redemption' do
      allow(ENV).to receive(:[]).with('BT_PRIVATE_KEY').and_return('')
      allow(Rails.configuration.x).to receive(:app_base_url).and_return('https://')
      sign_in staff
      get status_path
      expect(response.parsed_body.dig('purchase', 'blockers').join).to include('BT_PRIVATE_KEY', 'APP_DOMAIN')
      expect(response.parsed_body.dig('redemption', 'blockers')).to be_empty
      sign_in buyer
      get '/api/home'
      expect(response.parsed_body['giftCertificates']).to eq('canPurchase' => false, 'canRedeem' => true)
    end

    it 'keeps the verified term when the other price cannot be read' do
      allow(GiftCertificates::Policy).to receive(:quote).and_call_original
      allow(GiftCertificates::Policy).to receive(:quote).with(3).and_raise(Mongo::Error.new('private detail'))
      sign_in staff
      get status_path
      expect(response.parsed_body).to include('checkFailed' => true, 'fullyConfigured' => false)
      expect(response.body).not_to include('private detail')
      sign_in buyer
      get "#{base}/options"
      expect(response.parsed_body['options'].pluck('months')).to eq([1])
    end

    it 'rejects a stale purchase before payment when gift keys are no longer independent' do
      allow(ENV).to receive(:fetch).with('GIFT_CERTIFICATE_ENCRYPTION_KEY').and_return(ENV.fetch('GIFT_CERTIFICATE_LOOKUP_KEY'))
      sign_in staff
      get status_path
      expect(response.parsed_body.dig('purchase', 'blockers')).to eq(
        ['GIFT_CERTIFICATE_ENCRYPTION_KEY and GIFT_CERTIFICATE_LOOKUP_KEY must be different.']
      )
      expect(response.parsed_body.dig('redemption', 'blockers')).to be_empty
      sign_in buyer
      expect(gateway.transaction).not_to receive(:sale)
      post base, params: purchase_args, as: :json
      expect(response.status).to eq(422)
      expect(response.body).not_to include('GIFT_CERTIFICATE_')
      expect(GiftCertificate.count + Invoice.count).to eq(0)
    end

    it 'keeps unrelated Home content available and reports an unknown check when indexes cannot be read' do
      collection = GiftCertificate.collection
      allow(GiftCertificate).to receive(:collection).and_return(collection)
      allow(collection).to receive(:indexes).and_raise(Mongo::Error.new('private detail'))
      sign_in staff
      get status_path
      expect(response.parsed_body['checkFailed']).to be(true)
      expect(response.body).not_to include('private detail')
      sign_in buyer
      get '/api/home'
      expect(response.parsed_body.dig('member', 'id')).to eq(buyer.id.to_s)
      expect(response.parsed_body['giftCertificates']).to eq('canPurchase' => false, 'canRedeem' => false)
    end
  end

  context 'with confirmed transactions', requires_transactions: true do
    it 'keeps settled PDFs and assisted claims available while blocking new self-service claims' do
      details = claim
      SystemConfig::GIFT_CERTIFICATE_FLAGS.each { |key| SystemConfig.set(key, false) }
      sign_in buyer
      get "#{base}/#{gift.id}/pdf"
      expect(response.status).to eq(200)
      sign_in recipient
      post "#{base}/redeem", params: details, as: :json
      expect(response.status).to eq(403)
      expect(gift.reload).to be_available
      sign_in staff
      get "#{base}/options", params: { memberId: recipient.id.to_s }
      expect(response.parsed_body).to include('canPurchase' => false, 'canRedeem' => true)
      post "#{admin}/redeem", params: details, as: :json
      expect(response.status).to eq(200), response.body
      expect(gift.reload.member_id).to eq(recipient.id)
    end

    it 'keeps submitted sales pending, accepts a checkout once, and releases only on matching settlement' do
      sign_in buyer
      quote = purchase_args
      expect(gateway.transaction).to receive(:sale).once do |args|
        expect(args[:amount]).to eq(65)
        double(success?: true, transaction: sale_for(GiftCertificate.first, 'submitted_for_settlement'))
      end
      2.times do
        post base, params: quote, as: :json
        expect(response.status).to eq(202), response.body
        expect(response.parsed_body['status']).to eq('pending')
      end
      # Retrying an already reserved order does not need new-sale configuration.
      allow(GiftCertificates::Policy).to receive(:quote).and_return(nil)
      post base, params: quote, as: :json
      expect(response.status).to eq(202), response.body
      expect(response.parsed_body['status']).to eq('pending')
      order = GiftCertificate.first
      expect(order.id).to eq(1001)
      expect(order.invoice.settled).to be(false)
      expect(order.invoice.plan_id).to be_nil
      expect(order.invoice.resource_class).to eq('gift_certificate')
      expect { order.invoice.submit_for_settlement }.to raise_error(Error::UnprocessableEntity)
      expect(Invoice.oldest_active_invoice_for_member_matching_amount(buyer.id, 65)).to be_nil
      get "#{base}/#{order.id}/pdf"
      expect(response.status).to eq(404)
      2.times { GiftCertificates::Settlement.observe!(order.id, sale_for(order)) }
      expect(order.reload.status).to eq('outstanding')
      expect(order.invoice.settled).to be(true)
      expect(buyer.reload.status).to eq('inactive')
      expect(AuditLog.where(event_type: 'gift_certificate_purchased').count).to eq(1)
      expect(order.delivery_events).to contain_exactly('receipt', 'ready', 'purchase', 'treasurer_purchase')
      get base
      expect(response.body).not_to include(GiftCertificates::Code.reveal(order))
      expect(response.parsed_body.first['canDownload']).to eq(true)
    end

    it 'commits one held gift before first fob and rejects a later refund, duplicate and legacy fallback' do
      sign_in recipient
      params = claim
      2.times do
        post "#{base}/redeem", params: params, as: :json
        expect(response.status).to eq(200), response.body
        expect(response.parsed_body['applicationState']).to eq('held')
      end
      expect(gift.reload.member_id).to eq(recipient.id)
      expect(gift.redeemed_at).to be_present
      expect(GiftRedemption.held.count).to eq(1)
      expect { GiftCertificates::Refund.request!(gift.id, buyer) }.to raise_error(Error::UnprocessableEntity)
      expect { GiftMembership.redeem!(recipient.id, actor: staff, attributes: { renew: 1 }, reference: params[:code]) }.to raise_error(Error::UnprocessableEntity)
      post "#{base}/redeem", params: params.merge(requestId: SecureRandom.uuid), as: :json
      expect(response.status).to eq(422)
      create(:card, member: recipient)
      2.times { GiftMembership.release_held!(recipient.id) }
      expect(GiftRedemption.first.applied_at).to be_present
      expect(recipient.reload.continuous_paid_membership_months).to eq(1)
      expect(AuditLog.all.map(&:attributes).to_s).not_to include(params[:code])
    end

    it 'freezes, restores and finally refunds without reopening on duplicate settlement' do
      sign_in buyer
      expect(BraintreeService::Transaction).not_to receive(:get_transaction)
      delete "/api/billing/transactions/#{gift.transaction_id}"
      expect(response.status).to eq(204), response.body
      expect(gift.reload.status).to eq('refund_requested')
      sign_in recipient
      post "#{base}/redeem", params: claim, as: :json
      expect(response.status).to eq(422)
      sign_in staff
      get admin
      expect(response.parsed_body.first['status']).to eq('refund_requested')
      expect(response.headers['Available-Items']).to eq('0')
      post "#{admin}/#{gift.id}/deny_refund", params: { reason: 'Verified with purchaser' }, as: :json
      expect(response.status).to eq(200), response.body
      expect(gift.reload).to be_available
      refund = double(id: 'refund1', refunded_transaction_id: gift.transaction_id, status: 'settled', amount: gift.amount, currency_iso_code: 'USD')
      expect(gateway.transaction).to receive(:refund).once.with(gift.transaction_id).and_return(double(success?: true, transaction: refund))
      delete "/api/admin/billing/transactions/#{gift.transaction_id}"
      expect(response.status).to eq(204), response.body
      GiftCertificates::Settlement.observe!(gift.id, sale_for(gift))
      expect(gift.reload.status).to eq('refunded')
      expect(gift.invoice.refunded).to be(true)
    end

    it 'uses the configured signer on new certificates and keeps old reprints private and stable' do
      SystemConfig.set('gift_certificate_authorized_by', 'A. Example, President')
      original = gift.authorized_by
      expect(original).to eq('A. Example, President')
      SystemConfig.set('gift_certificate_authorized_by', 'Changed')
      expect(gift.reload.authorized_by).to eq(original)
      sign_in buyer
      get "#{base}/#{gift.id}/pdf"
      expect(response.status).to eq(200)
      expect(response.body).to start_with('%PDF-')
      expect(response.headers['Cache-Control']).to include('no-store')
      sign_in recipient
      get "#{base}/#{gift.id}/pdf"
      expect(response.status).to eq(404)
      expect(BillingMailer.gift_ready(gift.id).body.encoded).not_to include(GiftCertificates::Code.reveal(gift))
    end

    it 'does not release a mismatched sale and retains an audit for a declined purchase' do
      pending = buy_gift(buyer, 'submitted_for_settlement')
      sale = sale_for(pending)
      allow(sale).to receive(:customer_details).and_return(double(id: 'wrong'))
      GiftCertificates::Settlement.observe!(pending.id, sale)
      expect(pending.reload.status).to eq('review')
      expect(pending.invoice.settled).to be(false)
      allow(gateway.transaction).to receive(:sale).and_return(double(success?: false))
      sign_in buyer
      post base, params: purchase_args, as: :json
      expect(response.parsed_body['status']).to eq('failed')
      expect(AuditLog.where(event_type: 'gift_certificate_purchase_failed').count).to eq(2)
    end

    %w[voided settlement_declined].each do |status|
      it "advances the reconciliation timestamp without repeating the review audit for a #{status} sale" do
        allow(gateway.transaction).to receive(:find).with(gift.transaction_id).and_return(sale_for(gift, status))
        GiftCertificates::Settlement.reconcile!(gift, gateway)
        expect(gift.reload.status).to eq('review')

        travel 5.minutes do
          GiftCertificates::Settlement.reconcile!(gift, gateway)
          expect(gift.reload.checked_at).to eq(Time.current)
          expect(gift.status).to eq('review')
          expect(AuditLog.where(event_type: 'gift_certificate_review_required').count).to eq(1)
        end
      end
    end

    it 'reconciles a timeout and delivers each notification once' do
      sign_in buyer
      args = purchase_args
      expect(gateway.transaction).to receive(:sale).once.and_raise(Timeout::Error)
      2.times { post base, params: args, as: :json }
      order = GiftCertificate.first
      expect(order.status).to eq('pending')
      expect(gateway.transaction).to receive(:search).and_return([sale_for(order)])
      order.set(created_at: 4.minutes.ago)
      GiftCertificateReconciliationJob.perform_now
      expect(order.reload).to be_available
      expect(BillingMailer).to receive(:receipt).once.and_return(double(message: true, deliver_now: true))
      expect(BillingMailer).to receive(:gift_ready).once.and_return(double(message: true, deliver_now: true))
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including('purchase successful'), 'interface-log', hash_including(:client_msg_id))
      SystemConfig.set('slack_channel_treasurer', 'finance')
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including(buyer.fullname, 'purchased', '1 month', '$65.00'), 'finance', hash_including(:client_msg_id))
      2.times { GiftCertificateDeliveryJob.perform_now(order.id) }
      expect(order.reload.delivery_events).to be_empty
    end

    it 'keeps an uncertain Treasurer send for review without blocking the interface log or repeating the post' do
      buyer.set(firstname: 'Lee &', lastname: '<Team>')
      gift.set(months: 3, amount_cents: 19_025, delivery_events: %w[treasurer_purchase purchase])
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including('Lee &amp; &lt;Team&gt;', '3 months', '$190.25'), 'treasurer',
        hash_including(:client_msg_id)).and_raise(Timeout::Error)
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including('purchase successful'), 'interface-log', hash_including(:client_msg_id))
      2.times { GiftCertificateDeliveryJob.perform_now(gift.id) }
      expect(GiftCertificate.collection.find(_id: gift.id).first.fetch('sending').keys).to eq(['treasurer_purchase'])
    end

    it 'reports the purchaser, actual recipient and expiration at application only to the treasurer' do
      create(:card, member: recipient)
      recipient.reload
      details = claim
      gift.set(delivery_events: [])
      sign_in staff
      2.times { post "#{admin}/redeem", params: details, as: :json }
      expect(response.status).to eq(200), response.body
      date = recipient.reload.membership_expires_at.in_time_zone('America/New_York').strftime('%B %-d, %Y')
      recipient.set(expirationTime: 5.years.from_now.to_i * 1000)
      notices = []
      allow(Service::SlackConnector).to receive(:send_slack_message) do |text, channel, **options|
        notices << [text, channel, options[:client_msg_id]]
      end
      2.times { GiftCertificateDeliveryJob.perform_now(gift.id) }
      expect(notices.map(&:second)).to contain_exactly('treasurer', 'interface-log')
      expect(notices.map(&:last).compact.uniq.size).to eq(2)
      message = notices.find { |row| row.second == 'treasurer' }.first
      expect(message).to include(recipient.fullname, buyer.fullname, date, '1 month', '$65.00')
      expect(message).not_to include(staff.fullname)
      expect(notices.find { |row| row.second == 'interface-log' }.first).not_to include(buyer.fullname, recipient.fullname)
      expect(notices.to_s).not_to include(details[:code])
    end

    it 'reports a held redemption and then its real date once, even if member redemption is turned off' do
      details = claim
      gift.set(delivery_events: [])
      sign_in recipient
      post "#{base}/redeem", params: details, as: :json
      expect(response.status).to eq(200)
      messages = []
      allow(Service::SlackConnector).to receive(:send_slack_message) do |text, channel, **_options|
        messages << text if channel == 'treasurer'
      end
      GiftCertificateDeliveryJob.perform_now(gift.id)
      expect(messages.one?).to be(true)
      expect(messages.first).to include('first fob', recipient.fullname, buyer.fullname, '$65.00')
      SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED, false)
      create(:card, member: recipient)
      2.times { GiftMembership.release_held!(recipient.id) }
      2.times { GiftCertificateDeliveryJob.perform_now(gift.id) }
      expect(messages.length).to eq(2)
      expect(messages.last).to include(recipient.reload.membership_expires_at.in_time_zone('America/New_York').strftime('%B %-d, %Y'))
    end

    it 'skips a stale hold notice when the first fob arrives before Slack delivery' do
      details = claim
      gift.set(delivery_events: [])
      sign_in recipient
      post "#{base}/redeem", params: details, as: :json
      expect(response.status).to eq(200)
      expect(gift.reload.delivery_events).to include('treasurer_held')
      create(:card, member: recipient)
      GiftMembership.release_held!(recipient.id)
      date = recipient.reload.membership_expires_at.in_time_zone('America/New_York').strftime('%B %-d, %Y')
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including('redemption successful'), 'interface-log', hash_including(:client_msg_id))
      expect(Service::SlackConnector).to receive(:send_slack_message).once.with(
        a_string_including(recipient.fullname, buyer.fullname, date, '$65.00', '1 month'), 'treasurer', hash_including(:client_msg_id))
      2.times { GiftCertificateDeliveryJob.perform_now(gift.id) }
      expect(gift.reload.delivery_events).to be_empty
    end

    it 'prevents stale-tab claims and refuses partial or processor references in legacy entry' do
      sign_in buyer
      post "#{base}/redeem", params: claim, as: :json
      expect(response.status).to eq(403)
      expect(gift.reload).to be_available
      [gift.id.to_s, claim[:code].last(5), gift.transaction_id.upcase, gift.transaction_id.last(5)].each do |reference|
        expect { GiftMembership.redeem!(recipient.id, actor: staff, attributes: { renew: 1 }, reference: reference) }
          .to raise_error(Error::UnprocessableEntity)
      end
      expect(GiftRedemption.count).to eq(0)
    end

    it 'retries a unique code collision before making a second charge' do
      first = gift
      other = GiftCertificates::Code.generate
      allow(GiftCertificates::Code).to receive(:generate).and_return(GiftCertificates::Code.reveal(first), other)
      expect(gateway.transaction).to receive(:sale).once do |args|
        double(success?: true, transaction: sale_for(GiftCertificate.find_by(invoice_id: args[:order_id])))
      end
      sign_in buyer
      post base, params: purchase_args, as: :json
      expect(response.status).to eq(202), response.body
      expect(GiftCertificate.count).to eq(2)
      expect(Invoice.count).to eq(2)
      expect(GiftCertificate.order_by(_id: :desc).first.id).to be > first.id
    end

    it 'uses the three-month standard rate without discounts or promotions' do
      option = create(:invoice_option, quantity: 3, amount: 190, discount_id: 'ignore-me', plan_id: 'membership-three-month-recurring')
      expect(GiftCertificates::Policy.quote(3)[:amountCents]).to eq(19_000)
      option.update!(promotion_end_date: 2.days.from_now)
      expect(GiftCertificates::Policy.quote(3)).to be_nil
      expect(GiftCertificates::Policy.quote(12)).to be_nil
    end

    it 'keeps the sale frozen on refund failure and flags a disputed redeemed account without reversing credit' do
      allow(gateway.transaction).to receive(:refund).and_raise(Timeout::Error)
      expect { GiftCertificates::Refund.issue!(gift.id, staff, gateway) }.to raise_error(Error::Conflict)
      expect(gift.reload.status).to eq('review')
      expect { GiftCertificates::Refund.issue!(gift.id, staff, gateway) }.to raise_error(Error::UnprocessableEntity)
      second = buy_gift(buyer)
      sign_in buyer
      post "#{base}/redeem", params: { memberId: buyer.id.to_s, requestId: SecureRandom.uuid,
        code: GiftCertificates::Code.reveal(second) }, as: :json
      expect(response.status).to eq(200), response.body
      disputed = sale_for(second)
      allow(disputed).to receive(:disputes).and_return([double])
      GiftCertificates::Settlement.handle_notification(disputed)
      expect(second.reload.status).to eq('redeemed')
      expect(second.review_reason).to be_present
      expect(GiftRedemption.held.count).to eq(1)
    end

    it 'keeps unconfirmed gifts out of first-fob invoice settlement' do
      pending = buy_gift(buyer, 'submitted_for_settlement')
      create(:card, member: buyer)
      expect(pending.reload.status).to eq('pending')
      expect(pending.invoice.settled).to eq(false)
      expect(buyer.reload.continuous_paid_membership_months).to eq(0)
    end

    it 'retries a failed printable without mailing a broken link or duplicating other events' do
      number = gift.id
      gift.set(delivery_events: ['ready'])
      allow(GiftCertificates::Printable).to receive(:new).and_return(double.tap { |p| allow(p).to receive(:render).and_raise(IOError) })
      expect(BillingMailer).not_to receive(:gift_ready)
      GiftCertificateDeliveryJob.perform_now(number)
      expect(gift.reload.delivery_events).to eq(['ready'])
    end

    it 'blocks both claims and purchases while an account is being removed' do
      order = gift
      buyer.set(gift_deletion_started_at: Time.current)
      expect { buy_gift(buyer) }.to raise_error(Error::Forbidden)
      recipient.set(gift_deletion_started_at: Time.current)
      sign_in recipient
      post "#{base}/redeem", params: claim, as: :json
      expect(response.status).to eq(409), response.body
      expect(order.reload).to be_available
      expect(GiftCertificate.count).to eq(1)
    end

    it 'retains an ambiguous mail dispatch for review' do
      gift.set(delivery_events: ['ready'])
      mail = double(message: true)
      expect(mail).to receive(:deliver_now).once.and_raise(Timeout::Error)
      allow(BillingMailer).to receive(:gift_ready).and_return(mail)
      2.times { GiftCertificateDeliveryJob.perform_now(gift.id) }
      expect(GiftCertificate.collection.find(_id: gift.id).first.dig('sending', 'ready')).to be_present
    end

    it 'allows exactly one of two recipients or a refund request to win' do
      code = claim[:code]
      people = [recipient, create(:member), buyer]
      number = gift.id
      outcomes = people.map do |person|
        Thread.new do
          if person == buyer
            GiftCertificates::Refund.request!(number, person)
          else
            GiftCertificates::Redemption.call(actor: person, recipient_id: person.id, code: code, ip: person.id.to_s, request_id: SecureRandom.uuid)
          end
          :won
        rescue Error::CustomError
          :lost
        end
      end.map(&:value)
      expect(outcomes.count(:won)).to eq(1)
      expect(GiftRedemption.count).to eq(gift.reload.status == 'redeemed' ? 1 : 0)
    end
  end
end
