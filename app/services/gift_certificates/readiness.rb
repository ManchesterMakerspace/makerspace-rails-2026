module GiftCertificates
  # One instance per request. Never persist a failed check or change a member
  # switch here. A restored index, key or price takes effect on the next read.
  class Readiness
    def report
      purchase = purchase_blockers
      redemption = redemption_blockers
      {
        deploymentEnabled: GiftCertificate.enabled?, salesPaused: sales_paused?,
        fullyConfigured: purchase_configuration.empty? && redemption.empty? && quotes.size == Policy::PLANS.size,
        checkFailed: !!@check_failed,
        purchase: { enabled: SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED), blockers: purchase },
        redemption: { enabled: SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED), blockers: redemption },
        plans: Policy::PLANS.keys.map do |months|
          variable = "GIFT_CERTIFICATE_PLAN_#{months}"
          { variable: variable, months: months, value: Policy.plan_id(months),
            source: ENV.key?(variable) ? 'override' : 'default', available: quotes.key?(months) }
        end
      }
    end

    def access(actor, recipient: actor, assisted: false)
      purchase = !assisted && Policy.buyer?(actor) && purchase_blockers.empty?
      redemption = Policy.redemption_enabled?(actor) && redemption_blockers.empty?
      { canPurchase: purchase, canRedeem: redemption && Policy.recipient?(recipient), redemptionEnabled: redemption }
    end

    def home(member)
      access(member).slice(:canPurchase, :canRedeem)
    rescue StandardError => error
      Rails.logger.warn("Gift availability check failed: #{error.class}")
      { canPurchase: false, canRedeem: false }
    end

    def purchase_blockers
      return purchase_configuration unless sales_paused?
      purchase_configuration + ['Sales are paused by GIFT_CERTIFICATE_SALES_PAUSED.']
    end

    def redemption_blockers
      @redemption_blockers ||= shared + index_issues(GiftRedemption, [%w[gift_certificate_id]])
    end

    def quotes
      @quotes ||= Policy::PLANS.keys.each_with_object({}) do |months, prices|
        quote = Policy.quote(months)
        prices[months] = quote if quote
      rescue StandardError => error
        failed("#{months}-month price", error)
      end
    end

    private

    def sales_paused?
      ENV['GIFT_CERTIFICATE_SALES_PAUSED'] == 'true'
    end

    def shared
      @shared ||= begin
        issues = []
        issues << 'Set GIFT_CERTIFICATES_ENABLED to true.' unless GiftCertificate.enabled?
        @lookup_key = check_key('LOOKUP', issues)
        issues.concat(index_issues(GiftCertificate, [%w[code_digest]]))
        issues.concat(transaction_issues)
        issues.concat(redis_issues)
        issues
      end
    end

    def purchase_configuration
      @purchase_configuration ||= begin
        issues = shared + index_issues(GiftCertificate, [%w[invoice_id], %w[purchaser_id purchase_request_id], %w[transaction_id]])
        encryption = check_key('ENCRYPTION', issues)
        if encryption && encryption == @lookup_key
          issues << 'GIFT_CERTIFICATE_ENCRYPTION_KEY and GIFT_CERTIFICATE_LOOKUP_KEY must be different.'
        end
        issues << 'Configure a valid APP_DOMAIN for certificate links (HTTPS in production).' unless Printable.valid_origin?
        issues << 'Set BT_ENV to sandbox or production.' unless %w[sandbox production].include?(ENV['BT_ENV'])
        %w[BT_MERCHANT_ID BT_PUBLIC_KEY BT_PRIVATE_KEY].each do |name|
          issues << "#{name} is missing." if ENV[name].blank?
        end
        issues << 'No verified one-month or three-month membership price.' if quotes.empty?
        issues
      end
    end

    def check_key(name, issues)
      Code.key(name)
    rescue KeyError
      issues << "GIFT_CERTIFICATE_#{name}_KEY is missing."
      nil
    rescue ArgumentError
      issues << "GIFT_CERTIFICATE_#{name}_KEY is malformed. Expected exactly 32 bytes encoded as strict Base64."
      nil
    end

    def transaction_issues
      return [] unless Mongoid.default_client.cluster.servers.any?(&:standalone?)
      ['MongoDB transactions require a replica set or sharded cluster.']
    rescue StandardError => error
      [failed('MongoDB transaction support', error)]
    end

    def redis_issues
      REDIS.ping
      []
    rescue StandardError => error
      [failed('Redis for gift rate limits', error)]
    end

    def index_issues(model, required)
      @indexes ||= {}
      # Shared checks run first and already report a failed index read.
      return [] if @indexes.key?(model) && @indexes[model].nil?
      indexes = @indexes[model] ||= model.collection.indexes.to_a
      required.filter_map do |fields|
        next if indexes.any? { |index| unique_index?(index, fields) }
        "Missing unique index on #{model.collection.name} (#{fields.join(', ')}). Run db:gift_certificate_indexes."
      end
    rescue StandardError => error
      @indexes[model] = nil
      [failed("#{model.name} indexes", error)]
    end

    def unique_index?(index, fields)
      return false unless index['unique'] && !index['sparse'] && index['key'].keys == fields
      filter = index['partialFilterExpression']
      return true if filter.nil?
      type = { 'gift_certificate_id' => 'number', 'transaction_id' => 'string' }[fields.first]
      type && filter == { fields.first => { '$type' => type } }
    end

    def failed(check, error)
      @check_failed = true
      Rails.logger.warn("Unable to check #{check}: #{error.class}")
      "Could not verify #{check}. Retry the check."
    end
  end
end
