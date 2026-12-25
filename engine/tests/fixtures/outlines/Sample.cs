namespace Demo
{
    public sealed class Service
    {
        public async Task<int> RunAsync(string name)
        {
            return 1;
        }

        internal static void Helper(int a) { }
    }

    public interface IThing { }

    public struct Vec { }
}
