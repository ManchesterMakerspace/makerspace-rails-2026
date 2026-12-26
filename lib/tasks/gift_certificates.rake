namespace :db do
  desc 'Create indexes required by gift certificate purchase and redemption'
  task gift_certificate_indexes: :environment do
    [GiftCertificate, GiftRedemption].each(&:create_indexes)
  end

  desc 'Create one synthetic settled gift for Playwright on a disposable test database'
  task :gift_certificate_fixture, [:buyer_email, :months] => :environment do |_task, args|
    abort 'Only available for enabled test installations' unless Rails.env.test? && GiftCertificate.enabled?
    Service::DatabaseSafety.ensure_safe_mlab_uri!(operation: 'Gift certificate fixture')
    purchaser = Member.find_by(email: args.fetch(:buyer_email))
    abort 'Missing test buyer' unless purchaser
    months = Integer(args.fetch(:months))
    abort 'Invalid test term' unless [1, 3].include?(months)
    code = GiftCertificates::Code.generate
    gift = MembershipPaidCredit.transaction do
      number = Counter.next_sequence_id('giftcertificate') + 1000
      tx = "fixture-#{SecureRandom.uuid}"
      amount = months == 1 ? 65 : 190
      invoice = Invoice.new(issuing_gift: true, member: purchaser, resource_class: 'gift_certificate',
        resource_id: number.to_s, due_date: Time.current, quantity: months, amount: amount,
        name: "Test gift ##{number}", settled_at: Time.current, transaction_id: tx)
      invoice.save!
      GiftCertificate.create!(GiftCertificates::Code.protect(code).merge(id: number, invoice_id: invoice.id,
        authorized_by: SystemConfig.gift_certificate_authorized_by,
        purchaser: purchaser, customer_id: purchaser.customer_id.presence || 'fixture', purchase_request_id: SecureRandom.uuid,
        purchase_fingerprint: SecureRandom.uuid, transaction_id: tx, purchased_at: Time.current,
        settled_at: Time.current, checked_at: Time.current, amount_cents: amount * 100, months: months, status: 'outstanding'))
    end
    puts({ id: gift.id, code: code, months: months }.to_json)
  end
end
