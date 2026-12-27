require 'swagger_helper'

RSpec.describe 'Gift certificate API', type: :request do
  include PortalGiftHelpers
  let(:buyer) { create(:member, customer_id: 'gift-api') }
  let(:staff) { create(:member, role: 'board_member') }
  let(:recipient) { create(:member) }
  let(:gift) { buy_gift(buyer) }
  let(:actor) { buyer }
  before do
    enable_portal_gifts
    buyer.update_permissions(billing: true)
    buyer.reload
    create(:invoice_option, plan_id: 'membership-one-month-recurring')
    sign_in actor if actor
  end

  record = { type: :object, required: %w[id months amountCents currency status canDownload canRefund],
    properties: {
      id: { type: :integer, minimum: 1001 }, months: { type: :integer, enum: [1, 3] },
      amountCents: { type: :integer, minimum: 1 }, currency: { type: :string }, status: { type: :string, enum: GiftCertificate::STATES },
      invoiceId: { type: :string }, transactionId: { type: :string, nullable: true },
      purchaserId: { type: :string }, purchaserName: { type: :string, nullable: true },
      memberId: { type: :string, nullable: true }, memberName: { type: :string, nullable: true },
      reviewReason: { type: :string, nullable: true }, applicationState: { type: :string, enum: %w[held applied review] },
      expirationTime: { type: :integer, nullable: true }, canDownload: { type: :boolean },
      canRequestRefund: { type: :boolean }, canRefund: { type: :boolean }, canDenyRefund: { type: :boolean }
    }.merge(%i[createdAt purchasedAt settledAt redeemedAt].to_h { |k| [k, { type: :string, format: 'date-time', nullable: true }] }) }
  request_id = { type: :string, pattern: '^[a-zA-Z0-9_-]{12,96}$' }
  code = { type: :string, pattern: '^[0-9]{14}$', writeOnly: true, description: 'Full 14 digits including Luhn check digit. Never send in a URL.' }

  path '/billing/gift_certificates/options' do
    get 'Read eligibility and one-time prices based on standard subscriptions' do
      tags 'Gift certificates'
      operationId 'giftCertificateOptions'
      produces 'application/json'
      security [sessionAuth: []]
      parameter name: :memberId, in: :query, type: :string, required: false, description: 'Board and admins only. Recipient eligibility without pricing.'
      response '200', 'Eligible actions and available terms after configuration checks' do
        schema type: :object, required: %w[options canPurchase canRedeem redemptionEnabled subscriber], properties: {
          redemptionEnabled: { type: :boolean, description: 'Whether this actor may redeem during maintenance, before checking the recipient.' },
          canPurchase: { type: :boolean }, canRedeem: { type: :boolean }, subscriber: { type: :boolean },
          nextPaymentDate: { type: :string, nullable: true },
          options: { type: :array, items: { type: :object, properties: {
            months: { type: :integer }, amountCents: { type: :integer }, currency: { type: :string }, priceVersion: { type: :string }
          } } } }
        run_test! { |res| expect(res.parsed_body['options'].first['amountCents']).to eq(6500) }
      end
      response '403', 'Cannot check another recipient' do
        let(:memberId) { recipient.id.to_s }
        run_test!
      end
    end
  end

  path '/billing/gift_certificates' do
    post 'Buy a gift using a saved payment method' do
      tags 'Gift certificates'
      operationId 'buyGiftCertificate'
      security [sessionAuth: []]
      consumes 'application/json'
      parameter name: :purchase, in: :body, schema: { type: :object,
        required: %w[months paymentMethodId requestId priceVersion], properties: {
          months: { type: :integer, enum: [1, 3] }, paymentMethodId: { type: :string, writeOnly: true },
          requestId: request_id, priceVersion: { type: :string } } }
      let(:purchase) { purchase_args }
      response '202', 'Check status for settlement before downloading' do
        schema record
        before do
          allow(gateway.transaction).to receive(:sale) do
            double(success?: true, transaction: sale_for(GiftCertificate.first, 'submitted_for_settlement'))
          end
        end
        run_test!(requires_transactions: true) { |res| expect(res.parsed_body['status']).to eq('pending') }
      end
      response '409', 'Quote changed or request ID conflict' do
        let(:purchase) { purchase_args.merge(priceVersion: 'stale') }
        run_test!
      end
      response '422', 'Invalid purchase details or purchase configuration unavailable' do
        let(:purchase) { purchase_args.merge(paymentMethodId: '') }
        run_test!
      end
      response '403', 'Purchaser ineligible or purchases disabled' do
        context 'ineligible purchaser' do
          let(:actor) { create(:member, status: 'pending') }
          run_test!
        end
        context 'when member purchases are off' do
          before { SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED, false) }
          run_test!
        end
      end
    end
  end

  ['', '/admin'].each do |prefix|
    admin = prefix.present?
    path "#{prefix}/billing/gift_certificates" do
      get(admin ? 'List certificates for board and admins, defaulting to outstanding' : 'List my purchases by purchase or creation time, newest first') do
        tags 'Gift certificates'
        operationId(admin ? 'adminGiftCertificates' : 'myGiftCertificates')
        security [sessionAuth: []]
        let(:actor) { admin ? staff : buyer }
        %i[page perPage].each { |k| parameter name: k, in: :query, type: :integer, required: false }
        if admin
          %i[status index purchaserId memberId from to].each { |k| parameter name: k, in: :query, type: :string, required: false }
        end
        response '200', 'Matching certificates' do
          header 'Total-Items', schema: { type: :integer }
          if admin
            header 'Available-Items', schema: { type: :integer }
          else
            header 'Gift-Status-Counts', schema: { type: :string },
              description: 'JSON object of nonzero status counts for the signed-in purchaser across all pages.'
          end
          schema type: :array, items: record
          before { gift }
          run_test!(requires_transactions: true) do |res|
            expect(res.parsed_body.first['id']).to eq(gift.id)
            expect(res.headers['Total-Items']).to eq('1')
            if admin
              expect(res.headers['Available-Items']).to eq('1')
              expect(res.headers['Gift-Status-Counts']).to be_nil
            else
              expect(JSON.parse(res.headers.fetch('Gift-Status-Counts'))).to eq('outstanding' => 1)
            end
          end
        end
        response '401', 'Sign in required' do
          let(:actor) { nil }
          run_test!
        end
        if admin
          response '403', 'Staff access required' do
            let(:actor) { buyer }
            run_test!
          end
        end
      end
    end

    path "#{prefix}/billing/gift_certificates/redeem" do
      post(admin ? 'Redeem for an eligible individual as board or admin' : 'Redeem for my signed-in account') do
        tags 'Gift certificates'
        operationId(admin ? 'adminRedeemGiftCertificate' : 'redeemGiftCertificate')
        security [sessionAuth: []]
        consumes 'application/json'
        parameter name: :claim, in: :body, schema: { type: :object,
          required: %w[code requestId memberId],
          properties: { code: code, requestId: request_id, memberId: { type: :string,
            description: 'Confirmed target. Self-service must match the signed-in account.' } } }
        let(:actor) { admin ? staff : recipient }
        let(:claim) do
          { code: GiftCertificates::Code.reveal(gift), requestId: SecureRandom.uuid, memberId: recipient.id.to_s }
        end
        response '200', 'Certificate consumed, membership applied or held' do
          schema record
          run_test!(requires_transactions: true) { |res| expect(res.parsed_body['status']).to eq('redeemed') }
        end
        response '403', 'Wrong account, redemption disabled for this actor or insufficient staff privileges' do
          let(:claim) { { memberId: recipient.id.to_s, code: '00000000000018', requestId: SecureRandom.uuid } }
          context 'wrong account' do
            let(:actor) { buyer }
            run_test!
          end
          unless admin
            context 'member redemption disabled' do
              let(:actor) { recipient }
              before { SystemConfig.set(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED, false) }
              run_test!
            end
          end
        end
        response '422', 'Unavailable redemption configuration, unavailable certificate or ineligible membership' do
          let(:claim) { { code: '00000000000001', requestId: SecureRandom.uuid, memberId: recipient.id.to_s } }
          run_test!
        end
        response '429', 'Too many attempts' do
          let(:claim) { { code: '00000000000001', requestId: SecureRandom.uuid, memberId: recipient.id.to_s } }
          before { allow(GiftCertificates::Policy).to receive(:throttle!).and_raise(Error::TooManyRequests.new) }
          run_test!
        end
      end
    end
  end

  path '/billing/gift_certificates/{id}/pdf' do
    get 'Download my settled, available certificate' do
      tags 'Gift certificates'
      operationId 'downloadGiftCertificate'
      security [sessionAuth: []]
      produces 'application/pdf'
      parameter name: :id, in: :path, type: :integer
      response '200', 'Private PDF file' do
        let(:id) { gift.id }
        run_test!(requires_transactions: true) { |res| expect(res.media_type).to eq('application/pdf') }
      end
      response '404', 'Not available to this purchaser' do
        let(:id) { 1001 }
        run_test!
      end
    end
  end

  path '/admin/billing/gift_certificates/{id}/deny_refund' do
    post 'Deny a pending refund and restore the certificate' do
      tags 'Gift certificates'
      operationId 'denyGiftRefund'
      security [sessionAuth: []]
      consumes 'application/json'
      parameter name: :id, in: :path, type: :integer
      parameter name: :decision, in: :body, schema: { type: :object, required: ['reason'],
        properties: { reason: { type: :string, maxLength: 240 } } }
      let(:actor) { staff }
      let(:id) { gift.id }
      let(:decision) { { reason: 'Purchaser withdrew request' } }
      response '200', 'Restored' do
        schema record
        before { GiftCertificates::Refund.request!(gift.id, buyer) }
        run_test!(requires_transactions: true)
      end
      response '409', 'No open request' do
        run_test!(requires_transactions: true)
      end
    end
  end
end
