class WelcomepiDirectory
  class Unverified < StandardError; end
  class HistoryExpired < StandardError; end

  PAGE_SIZE = 100

  def initialize(database = Mongoid.default_client.database)
    @database = database
  end

  def head
    row = collection('head').find(_id: 'directory').first
    stamp = row&.fetch('snapshotTime', nil)
    now = Time.current.to_i
    unless stamp.is_a?(Array) && stamp.size == 2 && stamp.all? { |part| part.is_a?(Integer) && part >= 0 } &&
           stamp.first.between?(now - 60, now + 5) && row['generation'].is_a?(String) && row['generation'].present? &&
           row['revision'].is_a?(Integer) && row['revision'] >= 0
      raise Unverified
    end
    row.slice('generation', 'revision', 'snapshotTime')
  end

  def changes(generation, after, target)
    current = head
    raise HistoryExpired unless current['generation'] == generation
    raise ArgumentError unless after.between?(0, target) && target <= current['revision']
    count = [PAGE_SIZE, target - after].min
    rows = collection('changes').find(generation: generation, revision: { '$gt' => after, '$lte' => target },
      expiresAt: { '$gt' => Time.current }).sort(revision: 1).limit(count).to_a if count.positive?
    rows ||= []
    unless rows.length == count && rows.each_with_index.all? { |row, i| row['revision'] == after + i + 1 }
      raise HistoryExpired
    end
    { generation: generation, target: target, after: after + count, changes: rows.map do |row|
      id = row.fetch('id')
      row.slice('collection', 'deleted').merge('id' => id.is_a?(BSON::ObjectId) ? { '$oid' => id.to_s } : id)
    end }
  end

  private

  def collection(suffix)
    @database["welcomepi_directory_#{suffix}"].with(read: { mode: :primary }, read_concern: { level: :majority })
  end
end
