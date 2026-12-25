export type RateLoader = (from: string, to: string) => Promise<number>;

/** Convert prices, loading each exchange rate only once. */
export class PriceConverter {
  private readonly rates = new Map<string, Promise<number>>();
  private readonly loadRate: RateLoader;

  constructor(loadRate: RateLoader) {
    this.loadRate = loadRate;
  }

  async convert(cents: number, from: string, to: string): Promise<number> {
    let rate = this.rates.get(from);
    if (!rate) {
      rate = this.loadRate(from, to);
      this.rates.set(from, rate);
    }
    return Math.round(cents * (await rate));
  }
}
