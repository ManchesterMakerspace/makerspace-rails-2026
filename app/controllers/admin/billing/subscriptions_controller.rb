class Admin::Billing::SubscriptionsController < Admin::BillingController
  def index
    query = construct_query
    subs = query ? ::BraintreeService::Subscription.get_subscriptions(@gateway, query) : []
    return render_with_total_items(subs, { :each_serializer => BraintreeService::SubscriptionSerializer, adapter: :attributes })
  end

  def destroy
    subscription = ::BraintreeService::Subscription.get_subscription(@gateway, params[:id])
    ::BraintreeService::Subscription.cancel(@gateway, params[:id])

    ::Service::AuditLogger.log(
      log_type:       'member',
      event_type:     'subscription_cancelled',
      resource_type:  'Subscription',
      resource_id:    subscription.member&.id || current_member.id,
      actor:          current_member,
      subject:        subscription.member,
      after_snapshot: { subscription_id: params[:id] },
      slack_channel:  ::Service::SlackConnector.logs_channel
    )

    render json: {}, status: 204 and return
  end

  def cancellation_impact
    subscription = ::BraintreeService::Subscription.get_subscription(@gateway, params[:id])
    reservations = ReservationLifecycleService.cancellation_impact(subscription.resource)
    render json: {
      reservationCount: reservations.length,
      membershipExpiresAt: membership_expiration_for(subscription.resource)&.iso8601,
      reservations: reservations.map do |reservation|
        {
          id: reservation.id.to_s,
          title: reservation.title,
          calendarHtmlLink: reservation.calendar_html_link,
          startAt: reservation.start_at.iso8601,
          endAt: reservation.end_at.iso8601
        }
      end
    }
  end

  private 
  def membership_expiration_for(resource)
    case resource
    when Member
      resource.membership_expires_at
    when Group
      return nil if resource.expiry.blank?
      Time.at(resource.expiry.to_f / 1000).utc
    end
  end

  def construct_query
    query_params = subscription_query_params
    term = query_params[:search].presence
    member = Member.find_by(subscription_id: term) if term
    ids = subscription_ids(term, member) if term
    return if term && ids.empty?

    if query_params[:customer_id].present?
      customer = Member.find_by(customer_id: query_params[:customer_id])
      return unless customer&.subscription_id.present?
    end
    dates = BillingHistoryRange.bounds(query_params, member_scoped: member.present? || customer.present?)

    Proc.new do |search|
      search.ids.in(ids) if ids
      search.id.is(customer.subscription_id) if customer
      if dates[:start_date] && dates[:end_date]
        search.created_at.between(dates[:start_date], dates[:end_date])
      elsif dates[:start_date]
        search.created_at >= dates[:start_date]
      elsif dates[:end_date]
        search.created_at <= dates[:end_date]
      end

      query_array(query_params[:subscription_status], search.status) unless query_params[:subscription_status].nil?
      query_array(query_params[:plan_id], search.plan_id) unless query_params[:plan_id].nil?
    end
  end

  def subscription_ids(term, member)
    # Manage Subscription links carry the current ID. Past membership
    # subscriptions remain associated with the member on their invoices.
    if member
      previous = Invoice.where(member_id: member.id, resource_class: 'member').distinct(:subscription_id)
      return ([member.subscription_id] + previous).compact_blank.uniq
    end
    return [term] if Rental.where(subscription_id: term).exists? || Group.where(subscription_id: term).exists?

    Member.search(term).map(&:subscription_id).compact_blank.uniq
  end

  def subscription_query_params
    permitted = params.permit(
      :start_date,
      :startDate,
      :end_date,
      :endDate,
      :search,
      :customer_id,
      :customerId,
      :subscription_status => [],
      :subscriptionStatus => [],
      :plan_id => [],
      :planId => []
    )

    {
      start_date: permitted[:start_date] || permitted[:startDate],
      end_date: permitted[:end_date] || permitted[:endDate],
      search: permitted[:search],
      customer_id: permitted[:customer_id] || permitted[:customerId],
      subscription_status: permitted[:subscription_status] || permitted[:subscriptionStatus],
      plan_id: permitted[:plan_id] || permitted[:planId]
    }.compact
  end
end
